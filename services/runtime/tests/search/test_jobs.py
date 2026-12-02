"""Chat search over Job Finder (6d-2): read from the last fetched commit, never fetched, never
profile.json or seen.json; followed when the commit, the source or the clone changes."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.search.chunks import SEP
from syrion_runtime.search.indexer import Indexer
from syrion_runtime.search.jobs import JobsSource, documents, match_text
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.search.retrieve import Retriever
from syrion_runtime.sources import Sources
from syrion_runtime.storage.models import AuditEvent
from syrion_runtime.tools.job_finder import JobFinderReader, JobFinderStore, clean_match
from tests.tools.jobfinder_support import JobFinderRepo, git, jobrepo, local_git, match

__all__ = ["jobrepo"]

GUIDE = b"# Study guide\n\n_AI wrote it._\n\n## FastAPI basics\n\nRoutes and dependencies.\n"
REPORT = b"# Job matches\n\n## Today's lesson: SQLite FTS5\n\nBM25 ranks the passages.\n"


class CountingReader(JobFinderReader):
    """The real reader, counting reads and refusing to fetch."""

    reads: int = 0

    def fetch(self, repo: str) -> str | None:  # pragma: no cover - must never run
        raise AssertionError("indexing must never fetch")

    def read(self, repo: str) -> dict[str, Any]:
        type(self).reads += 1
        return super().read(repo)


@pytest.fixture
def clone(jobrepo: JobFinderRepo) -> Path:
    jobrepo.push(
        [
            match("m1", title="Python developer", company="Acme", why=["FastAPI services"]),
            match("m2", title="Data engineer", company="Globex", why=["SQLite pipelines"]),
        ],
        files={"guides/syrion.md": GUIDE, "reports/2026-12-01.md": REPORT},
    )
    return jobrepo.make_clone()


@pytest.fixture
def jobstore(engine: Engine, clone: Path, jobrepo: JobFinderRepo, tmp_path: Path) -> JobFinderStore:
    jobstore = JobFinderStore(engine, git=local_git, protected=(str(tmp_path / "data"),))
    url = git(clone, "remote", "get-url", "origin")
    jobrepo.use_https_origin("https://github.com/example/job-finder.git")  # `jobs set` wants it
    jobstore.set(clone)
    git(clone, "remote", "set-url", "origin", url)
    return jobstore


@pytest.fixture
def jobs(jobstore: JobFinderStore, sources: Sources) -> JobsSource:
    CountingReader.reads = 0
    return JobsSource(jobstore, sources, CountingReader(local_git))


@pytest.fixture
def indexer(
    make_indexer: Callable[..., Indexer], permission: ChatSearchPermission, jobs: JobsSource
) -> Indexer:
    permission.enable_at_pc("jobs")
    indexer = make_indexer(jobs=jobs)
    indexer.run_pass()
    return indexer


def test_matches_the_lesson_and_guides_are_indexed(indexer: Indexer) -> None:
    assert set(indexer.index.documents("jobs")) == {
        "match/m1",
        "match/m2",
        "lesson/2026-12-01",
        "guide/syrion",
    }
    hits = indexer.index.search("fastapi", ["jobs"])
    assert {h.path for h in hits} == {"match/m1", "guide/syrion"}
    assert indexer.index.stats().embedded == indexer.index.stats().passages
    everything = " ".join(h.text for h in indexer.index.search("private name", ["jobs"]))
    assert "private" not in everything  # profile.json is in the repo but never read


def test_an_unchanged_commit_is_not_read_again(indexer: Indexer) -> None:
    assert CountingReader.reads == 1
    indexer.run_pass()
    assert CountingReader.reads == 1


def test_a_newer_fetched_commit_replaces_what_is_gone(
    indexer: Indexer, jobrepo: JobFinderRepo, clone: Path
) -> None:
    jobrepo.push([match("m3", title="Rust developer", company="Initech")])
    indexer.run_pass()
    assert "match/m3" not in indexer.index.documents("jobs")  # not fetched yet: nothing changes
    assert JobFinderReader(local_git).fetch(str(clone)) is None
    indexer.run_pass()
    # The old matches left the file; the guide and the lesson are still in the repository.
    assert set(indexer.index.documents("jobs")) == {"match/m3", "guide/syrion", "lesson/2026-12-01"}


def test_the_switch_the_source_or_the_clone_going_away_forgets_it(
    indexer: Indexer,
    permission: ChatSearchPermission,
    sources: Sources,
    jobstore: JobFinderStore,
) -> None:
    sources.disable("jobs", actor="owner")
    indexer.run_pass()
    assert indexer.index.documents("jobs") == {}
    sources.enable_at_pc("jobs")
    permission.enable_at_pc("jobs")
    indexer.run_pass()
    assert indexer.index.documents("jobs")
    jobstore.clear()
    indexer.run_pass()
    assert indexer.index.documents("jobs") == {}


def test_retrieval_cites_job_finder_and_audits_only_the_items(
    indexer: Indexer, permission: ChatSearchPermission, engine: Engine, jobstore: JobFinderStore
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
        "data engineer sqlite", budget_chars=20_000, remote=False, conversation_id=None
    )
    first = found.found[0].citation
    assert (first.source, first.path) == ("jobs", "match/m2")
    assert first.heading == f"Job Finder{SEP}Data engineer at Globex"
    assert "<<<SOURCE 1: Job Finder" in found.model_text()
    with engine.connect() as c:
        row = c.execute(select(AuditEvent.data).where(AuditEvent.type == "chat.searched")).one()
    data = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    assert "match/m2" in data["jobs"]
    assert "sqlite" not in json.dumps(data).casefold()
    jobstore.clear()  # no clone recorded: its passages are not used, even before a pass
    again = retriever.retrieve(
        "data engineer", budget_chars=20_000, remote=False, conversation_id=None
    )
    assert all(f.citation.source != "jobs" for f in again.found)


def test_a_match_is_written_out_in_plain_sentences() -> None:
    m = clean_match(match("m1", gaps=["Kubernetes"], salary="$90k", eligible=False))
    assert m is not None
    text = match_text(m)
    assert text.startswith("Developer m1 at Acme\nRemote, Canada; remote; full_time")
    assert "(marked not eligible)" in text
    assert "Gaps:\n- Kubernetes" in text
    assert "Salary: $90k" in text
    read = {"matches": [m] * 301, "report": None, "guides": []}
    assert len(documents(read)) == 300
