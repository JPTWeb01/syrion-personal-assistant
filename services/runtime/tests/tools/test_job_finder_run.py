"""Starting a fresh Job Finder run on GitHub (ADR-0045): the card, the token, the checks, the limit.

GitHub is a fake behind ``httpx2.MockTransport`` and git is a fake runner: nothing leaves the test.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import Engine

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.credentials import ApiKey, MemoryKeyStore
from syrion_runtime.gateway import (
    ExecutionError,
    PendingApproval,
    PermissionGateway,
    ProposalError,
    RiskTier,
    ToolRegistry,
)
from syrion_runtime.jobs_agent import JobsAgent
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import GitError, JobFinderStore, JobRefused
from syrion_runtime.tools.job_finder_run import (
    MAX_STARTS,
    STARTED_EVENT,
    TOOL,
    GitHubActions,
    JobFinderRun,
    github_repo,
    job_finder_run_tools,
    runs_page,
)
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for

TOKEN = "github_pat_" + "T" * 60
RUNS = "/repos/JPTWeb01/job-finder/actions/workflows/daily.yml/runs"
DISPATCH = "/repos/JPTWeb01/job-finder/actions/workflows/daily.yml/dispatches"


@dataclass
class FakeGitHub:
    queued: int = 0
    running: int = 0
    dispatch_status: int = 204
    runs_status: int = 200
    offline: bool = False
    requests: list[httpx2.Request] = field(default_factory=list)

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.offline:
            raise httpx2.ConnectError("no network", request=request)
        if request.method == "GET" and request.url.path == RUNS:
            status = request.url.params.get("status")
            count = self.queued if status == "queued" else self.running
            return httpx2.Response(self.runs_status, json={"total_count": count})
        if request.method == "POST" and request.url.path == DISPATCH:
            return httpx2.Response(self.dispatch_status, text=f"echo {TOKEN}")
        return httpx2.Response(404)

    def dispatches(self) -> list[httpx2.Request]:
        return [r for r in self.requests if r.method == "POST"]


@dataclass
class FakeGit:
    origin: str = "https://github.com/JPTWeb01/job-finder.git"
    fail: bool = False

    def __call__(self, repo: str, args: list[str], timeout: float) -> bytes:
        if self.fail:
            raise GitError("fatal")
        if args[:2] == ["rev-parse", "--show-toplevel"]:
            return repo.encode() + b"\n"
        if args[:3] == ["remote", "get-url", "origin"]:
            return self.origin.encode() + b"\n"
        raise AssertionError(args)


@dataclass
class Setup:
    gateway: PermissionGateway
    agent: JobsAgent
    sources: Sources
    store: JobFinderStore
    github: FakeGitHub
    git: FakeGit
    keys: MemoryKeyStore
    clock: FakeClock
    engine: Engine
    clone: str


@pytest.fixture
def setup(
    engine: Engine, clock: FakeClock, data_dir: Path, base: Path, key_store: MemoryKeyStore
) -> Setup:
    git = FakeGit()
    github = FakeGitHub()
    sources = Sources(engine)
    store = JobFinderStore(engine, git=git, protected=(str(data_dir),))
    clone = base / "job-finder"
    clone.mkdir()
    store.set(clone)
    run = JobFinderRun(
        engine,
        store,
        sources,
        github=GitHubActions(transport=httpx2.MockTransport(github.handler)),
        git=git,
        clock=clock,
    )
    gateway = PermissionGateway(
        engine,
        registry=ToolRegistry(job_finder_run_tools(run)),
        verifier=FakeVerifier(),
        clock=clock,
    )
    key_store.set("github", ApiKey(TOKEN))
    return Setup(
        gateway,
        JobsAgent(gateway, store),
        sources,
        store,
        github,
        git,
        key_store,
        clock,
        engine,
        str(store.get()),
    )


def _approve(gateway: PermissionGateway, pending: PendingApproval) -> None:
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )


def _start(setup: Setup) -> dict[str, object]:
    pending = setup.agent.propose_run()
    _approve(setup.gateway, pending)
    return setup.agent.execute(pending)


@pytest.mark.parametrize(
    ("origin", "repo"),
    [
        ("https://github.com/JPTWeb01/job-finder.git", "JPTWeb01/job-finder"),
        ("https://github.com/JPTWeb01/job-finder", "JPTWeb01/job-finder"),
        ("https://github.com/a-b/x.y_z/\n", "a-b/x.y_z"),
    ],
)
def test_the_repository_comes_from_a_github_origin(origin: str, repo: str) -> None:
    assert github_repo(origin) == repo
    assert runs_page(repo) == f"https://github.com/{repo}/actions/workflows/daily.yml"


@pytest.mark.parametrize(
    "origin",
    [
        "http://github.com/JPTWeb01/job-finder.git",
        "https://gitlab.com/JPTWeb01/job-finder.git",
        "https://user:secret@github.com/JPTWeb01/job-finder.git",
        "https://github.com.evil.example/JPTWeb01/job-finder.git",
        "https://github.com/JPTWeb01/job-finder/extra",
        "https://github.com/JPTWeb01/..",
        "https://github.com/JPTWeb01",
        "git@github.com:JPTWeb01/job-finder.git",
    ],
)
def test_any_other_origin_is_refused_without_quoting_it(origin: str) -> None:
    with pytest.raises(JobRefused) as refused:
        github_repo(origin)
    assert refused.value.code == "not_github"
    assert "secret" not in str(refused.value)


def test_the_card_is_high_risk_local_only_and_has_no_parameters(setup: Setup) -> None:
    (spec,) = job_finder_run_tools(
        JobFinderRun(setup.engine, setup.store, setup.sources, git=setup.git)
    )
    assert (spec.name, spec.risk_tier, spec.reversible, spec.local_only) == (
        TOOL,
        RiskTier.R2,
        False,
        True,
    )
    pending = setup.agent.propose_run()
    operation = pending.operation
    assert operation.tool == TOOL
    assert operation.risk_tier is RiskTier.R2
    assert operation.target == setup.clone
    assert operation.params == {}
    assert "daily.yml" in operation.scope
    assert "never applies" in operation.risks
    assert setup.github.requests == []  # nothing reaches GitHub before the passkey


def test_an_approved_start_dispatches_once_with_the_token_in_the_header_only(
    setup: Setup,
) -> None:
    result = _start(setup)
    assert result == {
        "started": True,
        "repo": "JPTWeb01/job-finder",
        "workflow": "daily.yml",
        "branch": "main",
        "runs_url": "https://github.com/JPTWeb01/job-finder/actions/workflows/daily.yml",
    }
    (sent,) = setup.github.dispatches()
    assert str(sent.url) == "https://api.github.com" + DISPATCH
    assert sent.headers["authorization"] == f"Bearer {TOKEN}"
    assert sent.headers["x-github-api-version"] == "2022-11-28"
    assert json.loads(sent.content) == {"ref": "main"}  # no inputs
    assert all(r.url.host == "api.github.com" for r in setup.github.requests)
    with setup.engine.connect() as connection:
        events = list(iter_events(connection))
    started = [e for e in events if e.type == STARTED_EVENT]
    assert len(started) == 1
    assert started[0].data == {"repo": "JPTWeb01/job-finder", "workflow": "daily.yml"}
    assert all(TOKEN not in json.dumps(e.data) for e in events)
    assert TOKEN not in json.dumps(result)


def test_without_a_token_nothing_is_proposed(setup: Setup) -> None:
    setup.keys.remove("github")
    with pytest.raises(ProposalError) as refused:
        setup.agent.propose_run()
    assert refused.value.detail.startswith("no_github_key")


def test_a_token_removed_after_approval_fails_the_card(setup: Setup) -> None:
    pending = setup.agent.propose_run()
    _approve(setup.gateway, pending)
    setup.keys.remove("github")
    with pytest.raises(ExecutionError) as failed:
        setup.agent.execute(pending)
    assert failed.value.code == "no_github_key"
    assert setup.github.requests == []


def test_without_a_clone_nothing_is_proposed(setup: Setup) -> None:
    setup.store.clear()
    with pytest.raises(JobRefused) as refused:
        setup.agent.propose_run()
    assert refused.value.code == "no_repo"


def test_switched_off_or_not_on_github_nothing_is_proposed(setup: Setup) -> None:
    setup.git.origin = "https://gitlab.com/JPTWeb01/job-finder.git"
    with pytest.raises(ProposalError) as refused:
        setup.agent.propose_run()
    assert refused.value.detail.startswith("not_github")
    setup.git.fail = True
    with pytest.raises(ProposalError) as refused:
        setup.agent.propose_run()
    assert refused.value.detail.startswith("not_github")
    setup.git.fail = False
    setup.git.origin = "https://github.com/JPTWeb01/job-finder.git"
    setup.sources.disable("jobs", actor="owner")
    with pytest.raises(ProposalError) as refused:
        setup.agent.propose_run()
    assert refused.value.detail.startswith("source_off")


@pytest.mark.parametrize(("queued", "running"), [(1, 0), (0, 1)])
def test_a_run_already_going_is_not_started_again(setup: Setup, queued: int, running: int) -> None:
    setup.github.queued, setup.github.running = queued, running
    with pytest.raises(ExecutionError) as failed:
        _start(setup)
    assert failed.value.code == "run_going"
    assert setup.github.dispatches() == []


def test_at_most_three_starts_in_24_hours(setup: Setup) -> None:
    for _ in range(MAX_STARTS):
        _start(setup)
        setup.clock.advance(hours=1)
    with pytest.raises(ProposalError) as refused:
        setup.agent.propose_run()
    assert refused.value.detail.startswith("run_limit")
    setup.clock.advance(hours=21, seconds=1)  # the first start is now over 24 hours ago
    _start(setup)
    assert len(setup.github.dispatches()) == MAX_STARTS + 1


def test_the_limit_is_checked_again_when_the_card_runs(setup: Setup) -> None:
    pending = setup.agent.propose_run()
    for _ in range(MAX_STARTS):
        _start(setup)
    _approve(setup.gateway, pending)
    with pytest.raises(ExecutionError) as failed:
        setup.agent.execute(pending)
    assert failed.value.code == "run_limit"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "github_key_rejected"),
        (403, "github_forbidden"),
        (404, "github_not_found"),
        (422, "github_refused"),
        (302, "github_error"),  # a redirect is never followed
        (500, "github_error"),
    ],
)
def test_github_refusing_the_start_is_a_short_code(setup: Setup, status: int, code: str) -> None:
    setup.github.dispatch_status = status
    with pytest.raises(ExecutionError) as failed:
        _start(setup)
    assert failed.value.code == code
    assert TOKEN not in str(failed.value)
    with setup.engine.connect() as connection:
        assert not [e for e in iter_events(connection) if e.type == STARTED_EVENT]


def test_github_refusing_the_check_or_being_unreachable(setup: Setup) -> None:
    setup.github.runs_status = 401
    with pytest.raises(ExecutionError) as failed:
        _start(setup)
    assert failed.value.code == "github_key_rejected"
    setup.github.runs_status = 200
    setup.github.offline = True
    with pytest.raises(ExecutionError) as failed:
        _start(setup)
    assert failed.value.code == "github_offline"
    assert setup.github.dispatches() == []


def test_the_jobs_agent_may_propose_it(setup: Setup) -> None:
    from syrion_runtime.agents.registry import AgentRegistry

    assert AgentRegistry().get("jobs").tools == frozenset({"jobfinder.read", TOOL})  # type: ignore[union-attr]
