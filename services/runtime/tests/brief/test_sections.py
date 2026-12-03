"""What each section reads, and what it leaves out."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.brief import sections
from syrion_runtime.brief.sections import (
    inbox_section,
    jobs_section,
    next_item,
    projects_section,
)
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.search.jobs import JobsSource
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import JobFinderReader, JobFinderStore
from tests.brief.conftest import write
from tests.tools.jobfinder_support import JobFinderRepo, git, jobrepo, local_git, match

__all__ = ["jobrepo"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("## Next\n- [ ] one\n- [ ] two\n", "one"),
        ("## Next\n- [x] done\n* [ ] **bold** step\n", "bold step"),
        ("## Next:\n1) numbered\n", "numbered"),
        ("# Title\n## Now\n- not this\n## Next\n\nSome prose.\n- this\n", "this"),
        ("## Next\n### Soon\n- deeper is still Next\n", "deeper is still Next"),
        ("## Next\n## Later\n- after Next ended\n", None),
        ("## Next\n- [x] all done\n", None),
        ("- no heading\n", None),
        ("## Next\n- " + "x" * 500 + "\n", "x" * 199 + "…"),
    ],
)
def test_next_item(text: str, expected: str | None) -> None:
    got = next_item(text)
    if expected is not None and expected.endswith("…"):
        assert got is not None
        assert len(got) <= sections.MAX_TEXT
        return
    assert got == expected


def test_next_item_cleans_control_characters() -> None:
    assert next_item("## Next\n- ring\x07 the bell\x1b[31m\n") == "ring the bell[31m"


def test_inbox_lists_notes_directly_in_the_folder(reader: VaultReader) -> None:
    assert inbox_section(reader) == {
        "state": "ok",
        "count": 2,
        "suggested": 0,
        "more": False,
        "notes": ["Call the dentist", "Recipe idea"],
    }


def test_inbox_counts_the_notes_with_a_suggested_folder(reader: VaultReader) -> None:
    listed = inbox_section(reader)["notes"]
    paths = {f"00_Inbox/Mobile/{name}.md" for name in listed}
    one = sorted(paths)[:1]
    gone = "00_Inbox/Mobile/Moved away.md"  # suggested, then moved: no longer counted
    section = inbox_section(reader, lambda: frozenset([*one, gone]))
    assert section["suggested"] == 1


def test_inbox_without_a_folder_or_vault(
    reader: VaultReader, brief_vault: Path, sources: Sources
) -> None:
    for path in (brief_vault / "00_Inbox" / "Mobile").rglob("*"):
        if path.is_file():
            path.unlink()
    assert inbox_section(reader)["count"] == 0
    (brief_vault / "00_Inbox" / "Mobile" / "Older").rmdir()
    (brief_vault / "00_Inbox" / "Mobile").rmdir()
    assert inbox_section(reader) == {"state": "unavailable", "code": "no_folder"}
    sources.disable("vault", actor="owner")
    assert inbox_section(reader) == {"state": "unavailable", "code": "no_vault"}


def test_inbox_counts_beyond_the_names_it_shows(reader: VaultReader, brief_vault: Path) -> None:
    for n in range(12):
        write(brief_vault / "00_Inbox" / "Mobile" / f"n{n:02}.md", "x")
    got = inbox_section(reader)
    assert got["count"] == 14
    assert len(got["notes"]) == sections.MAX_INBOX_NAMES


def test_a_restricted_inbox_folder_is_not_read(reader: VaultReader, brief_vault: Path) -> None:
    write(brief_vault / "00_Inbox" / "Mobile_Restricted" / "x.md", "secret")
    assert reader.folder_notes(reader.vault(), "00_Inbox/Mobile_Restricted") is None  # type: ignore[arg-type]
    assert reader.folder_notes(reader.vault(), "../outside") is None  # type: ignore[arg-type]
    assert reader.folder_notes(reader.vault(), ".obsidian") is None  # type: ignore[arg-type]


def test_projects_reads_the_next_item_of_open_projects(reader: VaultReader) -> None:
    assert projects_section(reader) == {
        "state": "ok",
        "items": [
            {"note": "03_Projects/Bare.md", "name": "Bare", "status": None, "next": None},
            {
                "note": "03_Projects/DevQuiz.md",
                "name": "DevQuiz",
                "status": None,
                "next": "Write the quiz bank",
            },
            {
                "note": "03_Projects/Syrion.md",
                "name": "Syrion",
                "status": "active",
                "next": "Morning brief on the dashboard",
            },
        ],
        "more": False,
    }


def test_projects_caps_the_list(reader: VaultReader, brief_vault: Path) -> None:
    for n in range(sections.MAX_PROJECTS + 2):
        write(brief_vault / "03_Projects" / f"P{n:02}.md", "# P\n")
    got = projects_section(reader)
    assert len(got["items"]) == sections.MAX_PROJECTS
    assert got["more"] is True


class NoFetch(JobFinderReader):
    def fetch(self, repo: str) -> str | None:  # pragma: no cover - must never run
        raise AssertionError("the brief must never fetch")


@pytest.fixture
def jobs(
    engine: Engine, jobrepo: JobFinderRepo, sources: Sources, base: Path
) -> tuple[JobsSource, JobFinderRepo]:
    jobrepo.push(
        [
            match("old", found="2026-11-30", score=99),
            match("a", found="2026-12-01", score=80, title="Python developer"),
            match("b", found="2026-12-01", score=70),
            match("c", found="2026-12-01", score=90, eligible=False),
        ]
    )
    clone = jobrepo.make_clone()
    store = JobFinderStore(engine, git=local_git, protected=(str(base / "data"),))
    url = git(clone, "remote", "get-url", "origin")
    jobrepo.use_https_origin("https://github.com/example/job-finder.git")
    store.set(clone)
    git(clone, "remote", "set-url", "origin", url)
    return JobsSource(store, sources, NoFetch(local_git)), jobrepo


def test_jobs_reads_the_newest_run_without_fetching(
    jobs: tuple[JobsSource, JobFinderRepo],
) -> None:
    source, repo = jobs
    got = jobs_section(source)
    assert got["state"] == "ok"
    assert got["date"] == "2026-12-01"
    assert got["new"] == 2
    assert [m["id"] for m in got["top"]] == ["a", "b"]
    assert got["top"][0] == {
        "id": "a",
        "title": "Python developer",
        "company": "Acme",
        "score": 80,
        "url": "https://jobs.example/a",
    }
    # A newer run pushed but not fetched stays unseen until Job Finder's read fetches it.
    repo.push([match("new", found="2026-12-02")])
    assert jobs_section(source)["date"] == "2026-12-01"


def test_jobs_unavailable(jobs: tuple[JobsSource, JobFinderRepo], sources: Sources) -> None:
    source, _ = jobs
    sources.disable("jobs", actor="owner")
    got = jobs_section(source)
    assert got["state"] == "unavailable"
    assert got["code"]
