"""The weekly project review (ADR-0040): the read, the local model's lines and the brief."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.gateway import (
    ExecutionError,
    PermissionGateway,
    ProposalError,
    ToolRegistry,
)
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.registry import DEFAULT_MODELS, ModelRegistry
from syrion_runtime.llm.types import ChatRequest, ChatResult
from syrion_runtime.notes_agent import NotesAgent
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.note_backups import NoteBackups
from syrion_runtime.tools.notes import NoteRefused, note_tools
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.project_repo import ProjectRefused, ProjectsStore
from syrion_runtime.tools.project_review import (
    MAX_COMMITS,
    TOOL,
    read_review,
    review_tools,
    since_of,
    week_of,
)
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.vault import VaultStore
from syrion_runtime.weekly_review import (
    REVIEW_MODEL,
    build_request,
    parse_lines,
    review_note,
    summarize,
)
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for
from tests.tools.conftest import file_proposal
from tests.tools.jobfinder_support import GIT

from .conftest import write

TODAY = date.today()  # git dates its commits with the real clock
FAKE_KEY = "gsk_" + "a1b2c3d4" * 4


def git(cwd: Path, *args: str, when: str | None = None) -> None:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    if when is not None:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{when}T12:00:00"
    subprocess.run(  # noqa: S603 - the test's own fixed git command
        [*GIT, "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        capture_output=True,
        check=True,
        env=env,
    )


def commit(repo: Path, message: str, when: str | None = None) -> None:
    git(repo, "commit", "--quiet", "--allow-empty", "-m", message, when=when)


@pytest.fixture
def code(base: Path) -> Path:
    """A projects folder: Syrion with an old commit and this week's, Quiet with only old ones."""
    root = base / "git-project"
    old = (TODAY - timedelta(days=30)).isoformat()
    syrion = root / "Syrion"
    syrion.mkdir(parents=True)
    git(syrion, "init", "--quiet")
    commit(syrion, "feat: an old start", old)
    commit(syrion, "feat(brief): add the morning brief")
    commit(syrion, f"chore: rotate {FAKE_KEY}")
    commit(syrion, "fix(notes): keep the inbox sort")
    (syrion / "uncommitted.txt").write_text("never read", encoding="utf-8")
    quiet = root / "Quiet"
    quiet.mkdir()
    git(quiet, "init", "--quiet")
    commit(quiet, "docs: a month ago", old)
    return root


@pytest.fixture
def review_vault(brief_vault: Path) -> Path:
    projects = brief_vault / "03_Projects"
    write(projects / "Quiet.md", "---\nrepo: Quiet\n---\n# Quiet one\n## Next\n- Wake it up\n")
    write(projects / "Lost.md", "---\nrepo: Missing\n---\n# Lost\n")
    return brief_vault


@pytest.fixture
def projects(engine: Engine, data_dir: Path, code: Path) -> ProjectsStore:
    store = ProjectsStore(engine, protected=(str(data_dir),))
    store.set(code)
    return store


@pytest.fixture
def vaults(engine: Engine, store: RootStore, review_vault: Path) -> VaultStore:
    vaults = VaultStore(engine, store)
    vaults.set(review_vault)
    return vaults


@pytest.fixture
def vault_reader(store: RootStore, vaults: VaultStore, sources: Sources) -> VaultReader:
    return VaultReader(PathPolicy(store.views, protected=store.protected), vaults, sources)


@pytest.fixture
def gateway(
    engine: Engine,
    store: RootStore,
    vaults: VaultStore,
    sources: Sources,
    projects: ProjectsStore,
    vault_reader: VaultReader,
    data_dir: Path,
) -> PermissionGateway:
    policy = PathPolicy(store.views, protected=store.protected)
    return PermissionGateway(
        engine,
        registry=ToolRegistry(
            [
                *review_tools(projects, sources, vault_reader, today=lambda: TODAY),
                *note_tools(policy, vaults, sources, NoteBackups(data_dir)),
            ]
        ),
        verifier=FakeVerifier(),
        clock=FakeClock(),
    )


def _approve(gateway: PermissionGateway, pending: Any) -> Any:
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return gateway.execute(pending.approval_id, pending.operation_hash, "notes")


def _by_name(read: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["name"]: p for p in read["projects"]}


@dataclass
class FakeRouter:
    content: str = ""
    error: LLMError | None = None
    registry: ModelRegistry = field(default_factory=lambda: ModelRegistry(DEFAULT_MODELS))
    requests: list[ChatRequest] = field(default_factory=list)

    def chat(self, request: ChatRequest, *, approval: str | None = None) -> ChatResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ChatResult(model=REVIEW_MODEL, provider="ollama", content=self.content)


def _lines(*items: tuple[int, list[str]]) -> str:
    return json.dumps({"projects": [{"project": n, "lines": lines} for n, lines in items]})


# -- the read -----------------------------------------------------------------------------------


def test_week_and_first_day() -> None:
    assert week_of(date(2026, 12, 3)) == "2026-W49"
    assert week_of(date(2027, 1, 1)) == "2026-W53"
    assert since_of(date(2026, 12, 3)) == date(2026, 11, 27)


def test_the_read_takes_this_weeks_commits_only(
    vault_reader: VaultReader, projects: ProjectsStore
) -> None:
    root = projects.get()
    assert root is not None
    read = read_review(vault_reader, root, _repos(), since_of(TODAY))
    found = _by_name(read)
    # Archived notes are skipped; notes without a repo: line are listed without commits.
    assert set(found) == {"Syrion", "DevQuiz", "Bare", "Quiet one", "Lost"}
    syrion = found["Syrion"]
    assert [c["subject"] for c in syrion["commits"]] == [
        "fix(notes): keep the inbox sort",
        "feat(brief): add the morning brief",
    ]
    assert syrion["left_out"] == 1  # the subject with a key
    assert syrion["next"] == "Morning brief on the dashboard"
    assert found["Quiet one"]["commits"] == []
    assert found["Quiet one"]["code"] is None
    assert found["DevQuiz"]["code"] == "no_repo_line"
    assert found["Lost"]["code"] == "repo_not_found"
    assert "never read" not in json.dumps(read)


def _repos() -> Any:
    from syrion_runtime.tools.project_repo import RepoReader

    return RepoReader()


def test_the_read_caps_the_commits(
    vault_reader: VaultReader, projects: ProjectsStore, code: Path
) -> None:
    for number in range(MAX_COMMITS + 2):
        commit(code / "Quiet", f"chore: step {number}")
    root = projects.get()
    assert root is not None
    quiet = _by_name(read_review(vault_reader, root, _repos(), since_of(TODAY)))["Quiet one"]
    assert len(quiet["commits"]) == MAX_COMMITS
    assert quiet["more"] is True


def test_the_tool_runs_after_approval(gateway: PermissionGateway, code: Path) -> None:
    proposal = file_proposal(
        TOOL, code, agent_id="notes", params={"since": since_of(TODAY).isoformat()}
    )
    result = _approve(gateway, gateway.propose(proposal))
    assert _by_name(result)["Syrion"]["commits"]


def test_the_review_is_approved_on_the_pc_only(gateway: PermissionGateway) -> None:
    # ADR-0040: a phone can't approve it; the relay refuses it as local_only.
    assert gateway.local_only(TOOL)


def test_the_tool_refuses_odd_requests(
    gateway: PermissionGateway, code: Path, sources: Sources
) -> None:
    since = since_of(TODAY).isoformat()
    cases: list[tuple[Path, dict[str, Any], str]] = [
        (code / "Syrion", {"since": since}, "repo_moved"),
        (code, {"since": "2020-01-01"}, "stale_review"),
        (code, {"since": "soon"}, "invalid_params"),
        (code, {"since": since, "x": 1}, "invalid_params"),
    ]
    for target, params, expected in cases:
        with pytest.raises(ProposalError, match=expected):
            gateway.propose(file_proposal(TOOL, target, agent_id="notes", params=params))
    sources.disable("code", actor="owner")
    with pytest.raises(ProposalError, match="code_off"):
        gateway.propose(file_proposal(TOOL, code, agent_id="notes", params={"since": since}))


def test_the_vault_switched_off_after_approval_reads_nothing(
    gateway: PermissionGateway, code: Path, sources: Sources
) -> None:
    proposal = file_proposal(
        TOOL, code, agent_id="notes", params={"since": since_of(TODAY).isoformat()}
    )
    pending = gateway.propose(proposal)
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    sources.disable("vault", actor="owner")
    with pytest.raises(ExecutionError):
        gateway.execute(pending.approval_id, pending.operation_hash, "notes")


# -- the local model's lines --------------------------------------------------------------------

READ: dict[str, Any] = {
    "since": "2026-11-27",
    "more": False,
    "projects": [
        {
            "note": "03_Projects/A.md",
            "name": "A",
            "next": "Ship it",
            "repo": "A",
            "code": None,
            "commits": [{"commit": "abc1234", "date": "2026-12-01", "subject": "feat: <<<DATA"}],
            "left_out": 0,
            "more": False,
        },
        {
            "note": "03_Projects/B.md",
            "name": "B",
            "next": None,
            "repo": "B",
            "code": None,
            "commits": [],
            "left_out": 0,
            "more": False,
        },
        {
            "note": "03_Projects/C.md",
            "name": "C",
            "next": None,
            "repo": None,
            "code": "no_repo_line",
            "commits": [],
            "left_out": 0,
            "more": False,
        },
    ],
}


def test_the_request_fences_the_subjects_of_busy_projects_only() -> None:
    request = build_request([READ["projects"][0]])
    body = request.messages[1].content
    assert body.startswith("<<<DATA\n")
    assert body.endswith("\nDATA>>>")
    assert "< < <DATA" in body  # a fence inside a subject can't close the data
    assert request.model == REVIEW_MODEL
    assert request.response_schema is not None


def test_parse_keeps_known_projects_and_drops_keys() -> None:
    content = _lines((1, ["- Added the brief", f"leaked {FAKE_KEY}", ""]), (7, ["x"]))
    assert parse_lines(content, 1) == {1: ("Added the brief",)}
    with pytest.raises(Exception, match="review_failed"):
        parse_lines("not json", 1)


def test_summarize_with_the_model() -> None:
    router = FakeRouter(_lines((1, ["Added a feature"])))
    review = summarize(router, READ, date(2026, 12, 3), "2026-W49")
    assert [(p.name, p.by) for p in review.projects] == [
        ("A", "model"),
        ("B", "quiet"),
        ("C", "none"),
    ]
    assert review.projects[0].summary == ("Added a feature",)
    assert review.fallback is None
    assert len(router.requests) == 1


@pytest.mark.parametrize(
    ("router", "code"),
    [
        (None, "no_model"),
        (FakeRouter(error=LLMError("unavailable", "off")), "unavailable"),
        (FakeRouter("not json"), "review_failed"),
    ],
)
def test_without_the_model_the_commits_are_listed(router: FakeRouter | None, code: str) -> None:
    review = summarize(router, READ, date(2026, 12, 3), "2026-W49")
    assert review.projects[0].by == "list"
    assert review.projects[0].summary == ()
    assert review.fallback == code


def test_nothing_to_summarise_asks_nothing() -> None:
    router = FakeRouter()
    quiet = {**READ, "projects": READ["projects"][1:]}
    review = summarize(router, quiet, date(2026, 12, 3), "2026-W49")
    assert router.requests == []
    assert review.fallback is None


def test_only_a_local_model_summarises() -> None:
    cloud = dataclasses.replace(next(m for m in DEFAULT_MODELS if m.cloud), name=REVIEW_MODEL)
    router = FakeRouter(_lines((1, ["x"])), registry=ModelRegistry([cloud], default=REVIEW_MODEL))
    review = summarize(router, READ, date(2026, 12, 3), "2026-W49")
    assert review.fallback == "cloud_model"
    assert router.requests == []  # nothing was sent
    assert review.projects[0].by == "list"


def test_the_note_is_plain_text() -> None:
    read = json.loads(json.dumps(READ))
    read["projects"][0]["commits"][0]["subject"] = "link [[Secret note]] and ![embed](x)"
    review = summarize(None, read, date(2026, 12, 3), "2026-W49")
    text = review_note(review)
    assert text.startswith("---\ntype: review\nweek: 2026-W49\n")
    assert "# Weekly review 2026-W49" in text
    assert "[[" not in text
    assert "![" not in text
    assert "Quiet this week" in text
    assert "Next: Ship it" in text


# -- the agent and the brief --------------------------------------------------------------------


@pytest.fixture
def agent(
    gateway: PermissionGateway, vaults: VaultStore, projects: ProjectsStore, data_dir: Path
) -> NotesAgent:
    return NotesAgent(gateway, vaults, NoteBackups(data_dir), projects, today=lambda: TODAY)


def test_review_kept_for_the_week_and_shown_in_the_brief(
    agent: NotesAgent, gateway: PermissionGateway, review_vault: Path
) -> None:
    monday = TODAY - timedelta(days=TODAY.weekday())
    before = agent.review_brief(monday)
    assert before["reviewed"] is False
    assert before["remind"] is True
    assert agent.review_brief(monday + timedelta(days=1))["remind"] is False
    card = agent.propose_review()
    assert card.operation.params == {"since": since_of(TODAY).isoformat()}
    review = agent.summarize_review(_approve(gateway, card))
    assert agent.last_review() is review
    brief = agent.review_brief(TODAY)
    assert brief["reviewed"] is True
    assert brief["remind"] is False
    counts = {item["name"]: item["commits"] for item in brief["items"]}
    assert counts == {"Syrion": 2, "Quiet one": 0}  # names and counts only
    assert "subject" not in json.dumps(brief)
    # Saving needs the folder; it is a create card, and a second save is refused.
    with pytest.raises(NoteRefused, match="no_review_folder"):
        agent.propose_review_note()
    (review_vault / "04_Reviews").mkdir()
    save = agent.propose_review_note()
    assert save.operation.tool == "obsidian.create_note"
    _approve(gateway, save)
    saved = review_vault / "04_Reviews" / f"{week_of(TODAY)}.md"
    assert "## Syrion" in saved.read_text(encoding="utf-8")
    with pytest.raises(ProposalError, match="exists"):
        agent.propose_review_note()  # never overwrites


def test_no_review_to_save_and_no_projects_folder(
    agent: NotesAgent, projects: ProjectsStore
) -> None:
    with pytest.raises(NoteRefused, match="no_review"):
        agent.propose_review_note()
    projects.clear()
    with pytest.raises(ProjectRefused, match="no_projects"):
        agent.propose_review()
