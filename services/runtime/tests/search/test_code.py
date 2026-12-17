"""Chat search over code projects (ADR-0054): the repositories the project notes name, read from
their last commit through git only, never the working folder, never source code; followed when a
commit, a note, the source or the projects folder changes."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.search.chunks import SEP
from syrion_runtime.search.code import CodeSource, is_manifest, manifest_text
from syrion_runtime.search.indexer import Indexer, VaultReader
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.search.retrieve import Retriever
from syrion_runtime.sources import Sources
from syrion_runtime.storage.models import AuditEvent
from syrion_runtime.tools.project_repo import ProjectsStore, RepoReader, run_git_offline
from tests.tools.jobfinder_support import git

FAKE_KEY = "gsk_" + "a1b2c3d4" * 4

PACKAGE = json.dumps(
    {
        "name": "devquiz",
        "scripts": {"dev": "next dev", "build": "next build"},
        "dependencies": {"next": "^15.1.0", "react": "^19.0.0"},
        "devDependencies": {"typescript": "^5.7.0"},
    }
)
PYPROJECT = """[project]
name = "quiz-api"
requires-python = ">=3.13"
dependencies = ["flask>=3.1", "sqlalchemy>=2.0"]

[dependency-groups]
dev = ["pytest>=8"]

[tool.ruff]
line-length = 100
"""


class Counter:
    """git as the reader runs it, counting what is read from the object store."""

    def __init__(self) -> None:
        self.blobs = 0

    def __call__(self, folder: str, args: list[str], timeout: float) -> bytes:
        if args[:2] == ["cat-file", "blob"]:
            self.blobs += 1
        return run_git_offline(folder, args, timeout)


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
    commit(
        repo,
        {
            "README.md": "# DevQuiz\nA quiz app for developers.\n## Stack\nNext.js and Flask.\n",
            "package.json": PACKAGE,
            "api/pyproject.toml": PYPROJECT,
            "api/app.py": "from flask import Flask\napp = Flask(__name__)\n",
            "web/page.tsx": "export default function Page() { return null }\n",
            "docs/ROADMAP.md": "# Roadmap\n- [x] Quizzes\n- [ ] Leaderboard\n",
            "docs/decisions/0001-flask.md": "# Use Flask for the API\nIt is small.\n",
            "node_modules/left-pad/package.json": '{"name": "left-pad"}',
            ".github/workflows/README.md": "# hidden folder\n",
        },
        "feat: first quiz",
    )
    commit(repo, {"docs/NOTES.md": "# Notes\nLeaderboard next.\n"}, "docs: notes on leaderboard")
    return root


@pytest.fixture
def notes_with_repo(vault: Path) -> Path:
    folder = vault / "03_Projects"
    folder.mkdir()
    (folder / "DevQuiz.md").write_text(
        "---\ntitle: DevQuiz\nrepo: DevQuiz\n---\n# DevQuiz\nMy quiz app.\n", encoding="utf-8"
    )
    (folder / "Hidden.md").write_text(
        "---\nclassification: restricted\nrepo: DevQuiz\n---\nsecret project\n", encoding="utf-8"
    )
    (folder / "Elsewhere.md").write_text("---\nrepo: ../outside\n---\n", encoding="utf-8")
    return vault


@pytest.fixture
def projects_store(engine: Engine, data_dir: Path, projects: Path) -> ProjectsStore:
    store = ProjectsStore(engine, protected=(str(data_dir),))
    store.set(projects)
    return store


@pytest.fixture
def counter() -> Counter:
    return Counter()


@pytest.fixture
def code(
    projects_store: ProjectsStore,
    sources: Sources,
    reader: VaultReader,
    notes_with_repo: Path,
    counter: Counter,
) -> CodeSource:
    return CodeSource(projects_store, sources, reader, RepoReader(git=counter))


@pytest.fixture
def indexer(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission, code: CodeSource
) -> Indexer:
    permission.enable_at_pc("code")
    indexer = make_indexer(code=code)
    indexer.run_pass()
    return indexer


def _texts(indexer: Indexer, query: str) -> str:
    return "\n".join(h.text for h in indexer.index.search(query, ["code"]))


def test_the_named_repository_is_read_once_and_its_docs_indexed(code: CodeSource) -> None:
    repos = code.repos()
    assert repos is not None
    assert [(r.name, r.title, r.note) for r in repos] == [
        ("DevQuiz", "DevQuiz", "03_Projects/DevQuiz.md")
    ]


def test_docs_dependencies_commits_and_an_overview_are_indexed(indexer: Indexer) -> None:
    assert set(indexer.index.documents("code")) == {
        "DevQuiz:@overview",
        "DevQuiz:@commits",
        "DevQuiz:package.json",
        "DevQuiz:api/pyproject.toml",
        "DevQuiz:README.md",
        "DevQuiz:docs/ROADMAP.md",
        "DevQuiz:docs/NOTES.md",
        "DevQuiz:docs/decisions/0001-flask.md",
    }
    stack = _texts(indexer, "flask")
    assert "flask>=3.1" in stack
    hits = indexer.index.search("flask", ["code"])
    decision = [h for h in hits if h.path == "DevQuiz:docs/decisions/0001-flask.md"]
    assert decision
    assert "Use Flask for the API" in decision[0].heading
    assert "app = Flask" not in stack  # source code is never read
    overview = _texts(indexer, "language")
    assert "Python 1" in overview
    assert "TypeScript 1" in overview
    assert "left-pad" not in _texts(indexer, "left-pad")  # node_modules is skipped
    assert "notes on leaderboard" in _texts(indexer, "leaderboard")
    assert indexer.index.stats().embedded == indexer.index.stats().passages


def test_an_unchanged_commit_is_not_read_again(indexer: Indexer, counter: Counter) -> None:
    read = counter.blobs
    assert read > 0
    indexer.run_pass()
    assert counter.blobs == read


def test_a_new_commit_is_followed_and_what_is_gone_leaves(indexer: Indexer, projects: Path) -> None:
    repo = projects / "DevQuiz"
    git(repo, "rm", "--quiet", "docs/NOTES.md")
    commit(repo, {"README.md": "# DevQuiz\nNow with a Svelte front end.\n"}, "feat: svelte")
    indexer.run_pass()
    assert "DevQuiz:docs/NOTES.md" not in indexer.index.documents("code")
    assert "Svelte" in _texts(indexer, "svelte")


def test_only_the_last_commit_is_read_never_the_working_folder(
    indexer: Indexer, projects: Path
) -> None:
    repo = projects / "DevQuiz"
    (repo / "docs" / "DRAFT.md").write_text("# Draft\nuncommitted words\n", encoding="utf-8")
    (repo / ".env").write_text(f"KEY={FAKE_KEY}\n", encoding="utf-8")
    indexer.run_pass()
    assert "DevQuiz:docs/DRAFT.md" not in indexer.index.documents("code")
    assert "uncommitted" not in _texts(indexer, "uncommitted")


def test_a_file_or_subject_with_a_secret_is_left_out(
    make_indexer: Callable[..., Indexer],
    permission: ChatSearchPermission,
    code: CodeSource,
    projects: Path,
) -> None:
    repo = projects / "DevQuiz"
    commit(repo, {"docs/SETUP.md": f"# Setup\nkey {FAKE_KEY}\n"}, "docs: setup")
    git(repo, "commit", "--quiet", "--allow-empty", "-m", f"chore: rotate {FAKE_KEY}")
    permission.enable_at_pc("code")
    indexer = make_indexer(code=code)
    indexer.run_pass()
    assert "DevQuiz:docs/SETUP.md" not in indexer.index.documents("code")
    assert "rotate" not in _texts(indexer, "rotate")
    assert "docs: setup" in _texts(indexer, "setup")


def test_switches_the_source_the_vault_and_the_folder_each_stop_it(
    indexer: Indexer,
    permission: ChatSearchPermission,
    sources: Sources,
    projects_store: ProjectsStore,
) -> None:
    assert indexer.code_current()
    sources.disable("code", actor="owner")
    assert not indexer.code_current()
    indexer.run_pass()
    assert indexer.index.documents("code") == {}
    sources.enable_at_pc("code")
    permission.enable_at_pc("code")
    indexer.run_pass()
    assert indexer.index.documents("code")
    sources.disable("vault", actor="owner")
    assert not indexer.code_current()
    sources.enable_at_pc("vault")
    permission.disable("code", actor="owner")
    indexer.run_pass()
    assert indexer.index.documents("code") == {}
    permission.enable_at_pc("code")
    indexer.run_pass()
    assert indexer.index.documents("code")
    projects_store.clear()
    indexer.run_pass()
    assert indexer.index.documents("code") == {}


def test_a_repo_line_taken_out_forgets_the_repository(
    indexer: Indexer, notes_with_repo: Path
) -> None:
    (notes_with_repo / "03_Projects" / "DevQuiz.md").write_text("# DevQuiz\n", encoding="utf-8")
    indexer.run_pass()
    assert indexer.index.documents("code") == {}


def test_retrieval_cites_the_project_and_audits_only_paths(
    indexer: Indexer, permission: ChatSearchPermission, engine: Engine, sources: Sources
) -> None:
    retriever = Retriever(
        engine=engine,
        index=indexer.index,
        indexer=indexer,
        permission=permission,
        reader=indexer._reader,
        embedder=indexer.embedder,
    )
    found = retriever.retrieve(
        "what stack does devquiz use flask", budget_chars=20_000, remote=False, conversation_id=None
    )
    code_found = [f for f in found.found if f.citation.source == "code"]
    assert code_found
    assert code_found[0].citation.heading.startswith(f"Code project{SEP}DevQuiz{SEP}")
    assert "<<<SOURCE 1: Code project" in found.model_text()
    with engine.connect() as c:
        row = c.execute(select(AuditEvent.data).where(AuditEvent.type == "chat.searched")).one()
    data = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    assert data["code"]
    assert all(p.startswith("DevQuiz:") for p in data["code"])
    assert "flask>=3.1" not in json.dumps(data)
    sources.disable("code", actor="owner")  # off: its passages are not used, even before a pass
    again = retriever.retrieve("flask", budget_chars=20_000, remote=False, conversation_id=None)
    assert all(f.citation.source != "code" for f in again.found)


def test_dependency_files_are_summarised() -> None:
    assert is_manifest("package.json")
    assert is_manifest("a/b/c/requirements-dev.txt")
    assert not is_manifest("a/b/c/d/package.json")
    assert not is_manifest("src/app.py")
    summary = manifest_text("package.json", PACKAGE)
    assert "Dependencies: next ^15.1.0, react ^19.0.0" in summary
    assert "Development dependencies: typescript ^5.7.0" in summary
    assert "Scripts: dev, build" in summary
    py = manifest_text("pyproject.toml", PYPROJECT)
    assert "Python: >=3.13" in py
    assert "Dependency group dev: pytest>=8" in py
    assert "Tools configured: ruff" in py
    reqs = manifest_text("requirements.txt", "flask==3.1  # web\n-r base.txt\n\nrequests\n")
    assert reqs == "Requirements: flask==3.1, requests"
    assert manifest_text("package.json", "{not json") == "{not json"  # kept as cleaned text
