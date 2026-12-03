"""Reading a project's repository to refresh its note (ADR-0035): the folder, reads and tool."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.gateway import (
    ExecutionError,
    PermissionGateway,
    ProposalError,
    ToolRegistry,
)
from syrion_runtime.sources import Sources
from syrion_runtime.tools.project_repo import (
    MAX_DOC_BYTES,
    TOOL,
    ProjectRefused,
    ProjectsStore,
    RepoReader,
    project_tools,
    repo_line,
    repo_names,
)
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for

from .conftest import file_proposal, windows_only
from .jobfinder_support import git

FAKE_KEY = "gsk_" + "a1b2c3d4" * 4


def commit(repo: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", message)


@pytest.fixture
def projects(base: Path) -> Path:
    root = base / "git-project"
    repo = root / "DevQuiz"
    repo.mkdir(parents=True)
    git(repo, "init", "--quiet")
    commit(repo, {"README.md": "# DevQuiz\nA quiz app in Next.js.\n"}, "feat: first quiz")
    commit(
        repo,
        {"docs/ROADMAP.md": "# Roadmap\n- [x] Quizzes\n- [ ] Leaderboard\n"},
        "docs: roadmap",
    )
    return root


@pytest.fixture
def store(engine: Engine, data_dir: Path) -> ProjectsStore:
    return ProjectsStore(engine, protected=(str(data_dir),))


# -- the repo: line and its names --------------------------------------------------------------


def test_repo_line_reads_only_the_frontmatter() -> None:
    assert repo_line("---\nstatus: active\nrepo: DevQuiz\n---\n# X\n") == "DevQuiz"
    assert repo_line("\ufeff---\nREPO: 'Syrion-Ecosystem/App'\n---\n") == "Syrion-Ecosystem/App"
    assert repo_line("# X\nrepo: DevQuiz\n") is None  # not frontmatter
    assert repo_line("---\nstatus: a\n---\nrepo: DevQuiz\n") is None  # after it closes
    assert repo_line("---\nrepo:\n---\n") is None


@pytest.mark.parametrize(
    "value",
    ["", "..", "../outside", "a/../b", ".git", "C:/x", "a/b/c/d/e", "a*", "a /b", "a."],
)
def test_odd_repo_names_are_refused(value: str) -> None:
    with pytest.raises(ProjectRefused) as caught:
        repo_names(value)
    assert caught.value.code == "invalid_repo"


def test_repo_names_split_on_either_slash() -> None:
    assert repo_names("Syrion-Ecosystem\\App") == ("Syrion-Ecosystem", "App")
    assert repo_names("Syrion-Ecosystem/App") == ("Syrion-Ecosystem", "App")


# -- the projects folder -----------------------------------------------------------------------


def test_set_get_clear_with_an_audit(store: ProjectsStore, projects: Path, engine: Engine) -> None:
    assert store.get() is None
    assert store.set(projects) == str(projects)
    assert store.get() == str(projects)
    assert store.set(projects) == str(projects)  # again: an update
    assert store.clear() is True
    assert store.clear() is False
    with engine.connect() as connection:
        types = [e.type for e in iter_events(connection) if e.type.startswith("projects.")]
    assert types == ["projects.set", "projects.set", "projects.cleared"]


def test_set_refuses_the_data_folder_and_what_holds_it(
    store: ProjectsStore, data_dir: Path, base: Path
) -> None:
    for folder in (data_dir, base):
        with pytest.raises(ProjectRefused) as caught:
            store.set(folder)
        assert caught.value.code == "protected"
    with pytest.raises(ProjectRefused):
        store.set(base / "missing")


# -- resolving and reading ---------------------------------------------------------------------


def test_resolve_a_repository_inside_the_folder(projects: Path) -> None:
    reader = RepoReader()
    assert reader.resolve(str(projects), "DevQuiz") == str(projects / "DevQuiz")
    if (projects / "devquiz").exists():  # the file system ignores case (Windows, macOS)
        resolved = reader.resolve(str(projects), "devquiz")
        assert resolved.lower() == str(projects / "DevQuiz").lower()
    else:  # Linux: names are case-sensitive, so a differently cased name isn't the folder
        with pytest.raises(ProjectRefused, match="repo_not_found"):
            reader.resolve(str(projects), "devquiz")


def test_resolve_refuses_what_isnt_a_repository_top(projects: Path) -> None:
    reader = RepoReader()
    (projects / "plain").mkdir()
    (projects / "DevQuiz" / "src").mkdir()
    cases = {"plain": "not_a_repo", "DevQuiz/src": "not_a_repo", "missing": "repo_not_found"}
    for value, code in cases.items():
        with pytest.raises(ProjectRefused) as caught:
            reader.resolve(str(projects), value)
        assert caught.value.code == code, value


@windows_only
def test_resolve_refuses_a_junction_out_of_the_folder(projects: Path, base: Path) -> None:
    from tests.tools.test_fs import _junction

    elsewhere = base / "elsewhere"
    elsewhere.mkdir()
    git(elsewhere, "init", "--quiet")
    _junction(projects / "Link", elsewhere)
    with pytest.raises(ProjectRefused):
        RepoReader().resolve(str(projects), "Link")


def test_read_the_readme_roadmap_and_commits(projects: Path) -> None:
    repo = projects / "DevQuiz"
    facts = RepoReader().read(str(repo))
    assert facts["commit"] == git(repo, "rev-parse", "HEAD")
    assert facts["readme"] == {
        "name": "README.md",
        "found": True,
        "text": "# DevQuiz\nA quiz app in Next.js.",
        "left_out": None,
    }
    assert facts["roadmap"]["name"] == "docs/ROADMAP.md"
    assert "- [ ] Leaderboard" in facts["roadmap"]["text"]
    assert [c["subject"] for c in facts["commits"]] == ["docs: roadmap", "feat: first quiz"]
    assert facts["commits_left_out"] == 0


def test_only_the_last_commit_is_read_never_the_working_folder(projects: Path) -> None:
    repo = projects / "DevQuiz"
    (repo / "README.md").write_text("# Changed, not committed\n", encoding="utf-8")
    (repo / ".env").write_text(f"GROQ_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    facts = RepoReader().read(str(repo))
    assert "Changed" not in repr(facts)
    assert FAKE_KEY not in repr(facts)


def test_a_file_or_subject_with_a_secret_is_left_out(projects: Path) -> None:
    repo = projects / "DevQuiz"
    commit(repo, {"README.md": f"# DevQuiz\nkey {FAKE_KEY}\n"}, f"oops {FAKE_KEY}")
    facts = RepoReader().read(str(repo))
    assert facts["readme"]["left_out"] == "secret"
    assert facts["readme"]["text"] == ""
    assert facts["commits_left_out"] == 1
    assert FAKE_KEY not in repr(facts)


def test_a_huge_readme_is_left_out(projects: Path) -> None:
    repo = projects / "DevQuiz"
    commit(repo, {"README.md": "x" * (MAX_DOC_BYTES + 1)}, "big")
    facts = RepoReader().read(str(repo))
    assert facts["readme"]["left_out"] == "too_large"
    assert facts["readme"]["text"] == ""


def test_a_repository_without_commits_or_docs(projects: Path) -> None:
    empty = projects / "Empty"
    empty.mkdir()
    git(empty, "init", "--quiet")
    with pytest.raises(ProjectRefused) as caught:
        RepoReader().read(str(empty))
    assert caught.value.code == "no_commits"
    commit(empty, {"main.py": "print(1)\n"}, "start")
    facts = RepoReader().read(str(empty))
    assert facts["readme"]["found"] is False
    assert facts["roadmap"]["found"] is False
    assert len(facts["commits"]) == 1


# -- the tool through the gateway --------------------------------------------------------------

Setup = tuple[PermissionGateway, Sources]


@pytest.fixture
def setup(engine: Engine, clock: FakeClock, store: ProjectsStore) -> Setup:
    sources = Sources(engine)
    gateway = PermissionGateway(
        engine,
        registry=ToolRegistry(project_tools(store, sources)),
        verifier=FakeVerifier(),
        clock=clock,
    )
    return gateway, sources


def _proposal(target: Path | str, params: dict[str, Any]) -> Any:
    return file_proposal(TOOL, target, agent_id="notes", params=params)


def _run(gateway: PermissionGateway, target: Path, params: dict[str, Any]) -> Any:
    pending = gateway.propose(_proposal(target, params))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return gateway.execute(pending.approval_id, pending.operation_hash, "notes")


def test_the_tool_reads_after_approval(setup: Setup, store: ProjectsStore, projects: Path) -> None:
    store.set(projects)
    result = _run(setup[0], projects / "DevQuiz", {"repo": "DevQuiz"})
    assert result["repo"] == "DevQuiz"
    assert result["readme"]["found"] is True


def test_the_tool_refuses_without_a_folder_or_with_the_source_off(
    setup: Setup, store: ProjectsStore, projects: Path
) -> None:
    gateway, sources = setup
    target = projects / "DevQuiz"
    with pytest.raises(ProposalError, match="no_projects"):
        gateway.propose(_proposal(target, {"repo": "DevQuiz"}))
    store.set(projects)
    sources.disable("code", actor="owner")
    with pytest.raises(ProposalError, match="code_off"):
        gateway.propose(_proposal(target, {"repo": "DevQuiz"}))


def test_the_tool_refuses_a_target_that_doesnt_match(
    setup: Setup, store: ProjectsStore, projects: Path
) -> None:
    gateway, _ = setup
    store.set(projects)
    with pytest.raises(ProposalError, match="repo_moved"):
        gateway.propose(_proposal(projects, {"repo": "DevQuiz"}))
    with pytest.raises(ProposalError, match="invalid_params"):
        gateway.propose(_proposal(projects / "DevQuiz", {"repo": "DevQuiz", "x": 1}))


def test_switched_off_after_approval_nothing_is_read(
    setup: Setup, store: ProjectsStore, projects: Path
) -> None:
    gateway, sources = setup
    store.set(projects)
    pending = gateway.propose(_proposal(projects / "DevQuiz", {"repo": "DevQuiz"}))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    sources.disable("code", actor="owner")
    with pytest.raises(ExecutionError):
        gateway.execute(pending.approval_id, pending.operation_hash, "notes")
