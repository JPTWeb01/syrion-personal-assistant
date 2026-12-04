"""The Developer agent's repo check (ADR-0046): real repositories read offline, counts only."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.agents.registry import AgentRegistry
from syrion_runtime.developer_agent import BRIEF_ITEMS, DeveloperAgent
from syrion_runtime.gateway import (
    ExecutionError,
    PermissionGateway,
    ProposalError,
    ToolRegistry,
)
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.project_repo import ProjectRefused, ProjectsStore, RepoReader
from syrion_runtime.tools.repo_status import (
    MAX_PROJECTS,
    TOOL,
    check_repos,
    needs_attention,
    parse_status,
    repo_status_tools,
)
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.vault import VaultStore
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for
from tests.tools.conftest import file_proposal
from tests.tools.jobfinder_support import GIT

from .conftest import write

FAKE_KEY = "gsk_" + "a1b2c3d4" * 4


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    done = subprocess.run(  # noqa: S603 - the test's own fixed git command
        [
            *GIT,
            "-c",
            "init.defaultBranch=main",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        check=True,
        env=env,
    )
    return done.stdout.decode("utf-8", "replace")


def new_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "--quiet")
    return path


def commit_file(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", message)


@pytest.fixture
def code(base: Path) -> Path:
    """A projects folder with repositories in every state the check tells apart."""
    root = base / "git-project"
    origin = base / "origins" / "Clean.git"
    origin.parent.mkdir(parents=True)
    git(origin.parent, "init", "--quiet", "--bare", origin.name)
    # Clean: on main, pushed, nothing changed.
    clean = new_repo(root / "Clean")
    commit_file(clean, "readme.md", "clean\n", "first")
    git(clean, "remote", "add", "origin", str(origin))
    git(clean, "push", "--quiet", "-u", "origin", "main")
    # Busy: pushed once, then a commit not pushed, a changed file, two untracked ones whose
    # names must never be shown, a stash and an extra worktree.
    busy_origin = base / "origins" / "Busy.git"
    git(busy_origin.parent, "init", "--quiet", "--bare", busy_origin.name)
    busy = new_repo(root / "Busy")
    commit_file(busy, "app.py", "one\n", "first")
    git(busy, "remote", "add", "origin", str(busy_origin))
    git(busy, "push", "--quiet", "-u", "origin", "main")
    commit_file(busy, "app.py", "two\n", "second")
    (busy / "app.py").write_text("stashed\n", encoding="utf-8")
    git(busy, "stash", "push", "--quiet", "-m", "secret plans")
    (busy / "app.py").write_text("changed\n", encoding="utf-8")
    (busy / "salary-notes.txt").write_text("private", encoding="utf-8")
    (busy / "todo.txt").write_text("private", encoding="utf-8")
    git(busy, "worktree", "add", "--quiet", str(base / "side-trees" / "busy-feat"), "-b", "feat")
    # Branchy: everything committed, but on a feature branch.
    branchy = new_repo(root / "Branchy")
    commit_file(branchy, "a.txt", "a\n", "first")
    git(branchy, "checkout", "--quiet", "-b", "feature/login")
    # Local: commits, never pushed anywhere.
    local = new_repo(root / "Local")
    commit_file(local, "a.txt", "a\n", "first")
    # Empty: no commits yet.
    new_repo(root / "Empty")
    return root


@pytest.fixture
def repo_vault(brief_vault: Path) -> Path:
    projects = brief_vault / "03_Projects"
    (projects / "Syrion.md").unlink()  # its repo: line names a folder this test doesn't make
    for name in ("Clean", "Busy", "Branchy", "Local", "Empty"):
        write(projects / f"{name}.md", f"---\nrepo: {name}\n---\n# {name} app\n")
    write(projects / "Lost.md", "---\nrepo: Missing\n---\n# Lost\n")
    write(projects / "Done.md", "---\nstatus: done\nrepo: Clean\n---\n# Done\n")
    return brief_vault


@pytest.fixture
def projects(engine: Engine, data_dir: Path, code: Path) -> ProjectsStore:
    store = ProjectsStore(engine, protected=(str(data_dir),))
    store.set(code)
    return store


@pytest.fixture
def vault_reader(
    engine: Engine, store: RootStore, repo_vault: Path, sources: Sources
) -> VaultReader:
    vaults = VaultStore(engine, store)
    vaults.set(repo_vault)
    return VaultReader(PathPolicy(store.views, protected=store.protected), vaults, sources)


@pytest.fixture
def gateway(
    engine: Engine, sources: Sources, projects: ProjectsStore, vault_reader: VaultReader
) -> PermissionGateway:
    return PermissionGateway(
        engine,
        registry=ToolRegistry(repo_status_tools(projects, sources, vault_reader)),
        verifier=FakeVerifier(),
        clock=FakeClock(),
        agents=AgentRegistry(),
    )


def _check(vault_reader: VaultReader, code: Path) -> dict[str, dict[str, Any]]:
    result = check_repos(vault_reader, str(code), RepoReader())
    return {r["name"]: r for r in result["repos"]}


# -- the read -----------------------------------------------------------------------------------


def test_the_check_tells_each_state_apart(vault_reader: VaultReader, code: Path) -> None:
    result = check_repos(vault_reader, str(code), RepoReader())
    found = {r["name"]: r for r in result["repos"]}
    # Done notes are skipped; notes without a repo: line are counted, not listed.
    assert set(found) == {"Clean app", "Busy app", "Branchy app", "Local app", "Empty app", "Lost"}
    assert result["more"] is False

    clean = found["Clean app"]
    assert clean["branch"] == "main"
    assert clean["upstream"] is True
    assert (clean["ahead"], clean["behind"]) == (0, 0)
    assert (clean["changed"], clean["untracked"], clean["stashes"], clean["worktrees"]) == (
        0,
        0,
        0,
        0,
    )
    assert clean["other_branch"] is False
    assert clean["last_commit"] == date.today().isoformat()
    assert clean["attention"] is False

    busy = found["Busy app"]
    assert busy["ahead"] == 1
    assert busy["changed"] == 1
    assert busy["untracked"] == 2
    assert busy["stashes"] == 1
    assert busy["worktrees"] == 1
    assert busy["attention"] is True

    branchy = found["Branchy app"]
    assert branchy["branch"] == "feature/login"
    assert branchy["default_branch"] == "main"
    assert branchy["other_branch"] is True
    assert branchy["upstream"] is False
    assert branchy["attention"] is True

    local = found["Local app"]
    assert local["upstream"] is False
    assert local["ahead"] is None
    assert local["attention"] is True  # never pushed

    empty = found["Empty app"]
    assert empty["last_commit"] is None
    assert empty["code"] is None
    assert empty["attention"] is False

    assert found["Lost"]["code"] == "repo_not_found"
    assert found["Lost"]["attention"] is False

    shown = json.dumps(result)
    private_words = ("salary-notes", "todo.txt", "app.py", "secret plans", "busy-feat", "side-")
    for private in private_words:
        assert private not in shown


def test_the_check_counts_notes_without_a_repo_line(vault_reader: VaultReader, code: Path) -> None:
    # DevQuiz and Bare have no repo: line; Old site is archived and skipped before that.
    result = check_repos(vault_reader, str(code), RepoReader())
    assert result["without_repo"] == 2


def test_the_check_writes_nothing(vault_reader: VaultReader, code: Path) -> None:
    busy = code / "Busy"
    index = busy / ".git" / "index"
    # A file whose stat no longer matches the index would make a plain `git status` refresh it.
    (busy / "readme-new.md").write_text("x", encoding="utf-8")
    os.utime(busy / "app.py", (1_700_000_000, 1_700_000_000))
    before = index.read_bytes(), index.stat().st_mtime_ns
    _check(vault_reader, code)
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before
    assert not (busy / ".git" / "index.lock").exists()


def test_behind_alone_is_not_unfinished_work(
    vault_reader: VaultReader, code: Path, base: Path
) -> None:
    other = base / "other"
    git(base, "clone", "--quiet", str(base / "origins" / "Clean.git"), str(other))
    commit_file(other, "more.md", "x\n", "from elsewhere")
    git(other, "push", "--quiet")
    git(code / "Clean", "fetch", "--quiet")
    clean = _check(vault_reader, code)["Clean app"]
    assert (clean["ahead"], clean["behind"]) == (0, 1)
    assert clean["attention"] is False


def test_a_branch_that_looks_like_a_key_is_hidden(vault_reader: VaultReader, code: Path) -> None:
    git(code / "Branchy", "checkout", "--quiet", "-b", f"tmp-{FAKE_KEY}")
    branchy = _check(vault_reader, code)["Branchy app"]
    assert branchy["branch"] == "(hidden)"
    assert FAKE_KEY not in json.dumps(branchy)


def test_a_detached_head_is_another_branch(vault_reader: VaultReader, code: Path) -> None:
    git(code / "Local", "checkout", "--quiet", "--detach")
    local = _check(vault_reader, code)["Local app"]
    assert local["detached"] is True
    assert local["branch"] is None
    assert local["other_branch"] is True


def test_the_check_caps_the_projects(
    vault_reader: VaultReader, code: Path, repo_vault: Path
) -> None:
    for number in range(MAX_PROJECTS):
        write(repo_vault / "03_Projects" / f"Extra {number:02d}.md", "---\nrepo: Clean\n---\n")
    result = check_repos(vault_reader, str(code), RepoReader())
    assert len(result["repos"]) == MAX_PROJECTS
    assert result["more"] is True


def test_parse_status_reads_counts_only() -> None:
    out = b"\0".join(
        [
            b"# branch.oid (initial)",
            b"# branch.head (detached)",
            b"1 .M N... 100644 100644 100644 a a secret.txt",
            b"2 R. N... 100644 100644 100644 a a R100 new.txt",
            b"old.txt",
            b"u UU N... 100644 100644 100644 100644 a a a both.txt",
            b"? one",
            b"? two",
            b"! ignored",
            b"",
        ]
    )
    status = parse_status(out)
    assert status == {
        "branch": None,
        "detached": True,
        "upstream": False,
        "ahead": None,
        "behind": None,
        "changed": 3,
        "conflicts": 1,
        "untracked": 2,
    }
    assert "secret" not in json.dumps(status)


def test_a_failed_check_needs_no_attention() -> None:
    assert needs_attention({"code": "git_failed", "changed": 3}) is False
    assert needs_attention({"code": None, "behind": 4, "upstream": True}) is False


# -- the tool -----------------------------------------------------------------------------------


def _proposal(target: Path | str, **overrides: Any) -> Any:
    return file_proposal(TOOL, target, agent_id="developer", **overrides)


def test_the_tool_runs_after_approval(gateway: PermissionGateway, code: Path) -> None:
    pending = gateway.propose(_proposal(code))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    result = gateway.execute(pending.approval_id, pending.operation_hash, "developer")
    assert {r["name"] for r in result["repos"]} >= {"Clean app", "Busy app"}


def test_the_check_is_approved_on_the_pc_only(gateway: PermissionGateway) -> None:
    assert gateway.local_only(TOOL)


def test_only_the_developer_agent_may_propose_it(gateway: PermissionGateway, code: Path) -> None:
    with pytest.raises(ProposalError):
        gateway.propose(file_proposal(TOOL, code, agent_id="notes"))


def test_the_tool_refuses_odd_requests(
    gateway: PermissionGateway, code: Path, sources: Sources
) -> None:
    with pytest.raises(ProposalError, match="repo_moved"):
        gateway.propose(_proposal(code / "Busy"))
    with pytest.raises(ProposalError, match="invalid_params"):
        gateway.propose(_proposal(code, params={"repo": "Busy"}))
    sources.disable("code", actor="owner")
    with pytest.raises(ProposalError, match="code_off"):
        gateway.propose(_proposal(code))


def test_the_vault_switched_off_after_approval_reads_nothing(
    gateway: PermissionGateway, code: Path, sources: Sources
) -> None:
    pending = gateway.propose(_proposal(code))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    sources.disable("vault", actor="owner")
    with pytest.raises(ExecutionError):
        gateway.execute(pending.approval_id, pending.operation_hash, "developer")


# -- the agent and the brief --------------------------------------------------------------------


class Today:
    def __init__(self, day: date) -> None:
        self.day = day

    def __call__(self) -> date:
        return self.day


def test_the_agent_proposes_the_check(gateway: PermissionGateway, projects: ProjectsStore) -> None:
    agent = DeveloperAgent(gateway, projects)
    pending = agent.propose_status()
    assert pending.operation.tool == TOOL
    assert pending.operation.params == {}
    assert pending.operation.target == projects.get()
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    assert agent.execute(pending)["repos"]


def test_the_agent_needs_the_projects_folder(
    gateway: PermissionGateway, projects: ProjectsStore
) -> None:
    projects.clear()
    with pytest.raises(ProjectRefused, match="no_projects"):
        DeveloperAgent(gateway, projects).propose_status()


def _result(*repos: dict[str, Any]) -> dict[str, Any]:
    return {"checked_at": 1_800_000_000, "repos": list(repos), "without_repo": 0, "more": False}


def _repo(name: str, **fields: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "note": f"03_Projects/{name}.md",
        "name": name,
        "repo": name,
        "code": None,
        "branch": "main",
        "upstream": True,
        "last_commit": "2026-12-01",
        **fields,
    }
    item["attention"] = needs_attention(item)
    return item


def test_the_brief_shows_names_and_counts_of_todays_check(
    gateway: PermissionGateway, projects: ProjectsStore
) -> None:
    day = date(2026, 12, 4)
    today = Today(day)
    agent = DeveloperAgent(gateway, projects, today=today)
    assert agent.repos_brief(day) == {
        "state": "ok",
        "checked": False,
        "checked_at": None,
        "total": 0,
        "items": [],
    }
    agent.remember(
        _result(
            _repo("Quiet"),
            _repo("Busy", changed=2, untracked=1, ahead=3, stashes=1, branch="feature/x-secret"),
            _repo("Never pushed", upstream=False, ahead=None),
            {"note": "03_Projects/Lost.md", "name": "Lost", "repo": "Lost", "code": "x"},
        )
    )
    brief = agent.repos_brief(day)
    assert brief["checked"] is True
    assert brief["total"] == 3
    assert [i["name"] for i in brief["items"]] == ["Busy", "Never pushed"]
    busy = brief["items"][0]
    assert (busy["changed"], busy["untracked"], busy["ahead"], busy["stashes"]) == (2, 1, 3, 1)
    assert brief["items"][1]["unpushed"] is True
    assert "feature" not in json.dumps(brief)  # never a branch name
    assert agent.last_check() is not None
    # The next day, the check is gone from the page and the brief.
    today.day = day + timedelta(days=1)
    assert agent.last_check() is None
    assert agent.repos_brief(today.day)["checked"] is False


def test_the_brief_caps_its_items(gateway: PermissionGateway, projects: ProjectsStore) -> None:
    day = date(2026, 12, 4)
    agent = DeveloperAgent(gateway, projects, today=Today(day))
    agent.remember(_result(*(_repo(f"R{n}", changed=1) for n in range(BRIEF_ITEMS + 2))))
    brief = agent.repos_brief(day)
    assert len(brief["items"]) == BRIEF_ITEMS
    assert brief["more"] is True
