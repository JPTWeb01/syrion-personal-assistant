"""Job Finder's results as documents for Chat search (Part 6d-2, ADR-0033).

The index reads what the Jobs page shows, through the same ``JobFinderReader``: the matches, the
newest report's lesson and the study guides at the clone's last fetched ``origin/main``. It never
fetches (that stays the approved ``jobfinder.read``, so indexing makes no network request and
changes nothing in the clone) and never reads ``profile.json`` or ``seen.json``.

Everything here comes from job postings and Job Finder's own models: untrusted data (threat X3),
already cleaned field by field by the reader, and fenced again when Chat uses it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from syrion_runtime.search.chunks import Passage, split_note, split_text
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import (
    GIT_TIMEOUT_S,
    REF,
    SOURCE,
    GitError,
    JobFinderReader,
    JobFinderStore,
    JobRefused,
)

MAX_MATCHES = 300  # the best ones, so Job Finder can't fill the index on its own


@dataclass(frozen=True, slots=True)
class JobDoc:
    path: str  # "match/<id>", "guide/<project>" or "lesson/<date>"
    sha256: str
    passages: tuple[Passage, ...]


def _lines(label: str, items: list[str]) -> str:
    return f"{label}:\n" + "\n".join(f"- {item}" for item in items) if items else ""


def match_text(m: dict[str, Any]) -> str:
    where = [m["location"], "remote" if m["remote"] else "", "contract" if m["contract"] else ""]
    where.append(m["job_type"])
    facts = [f["fact"] for f in m["facts"]]
    parts = [
        f"{m['title']}" + (f" at {m['company']}" if m["company"] else ""),
        "; ".join(w for w in where if w),
        f"Job Finder's score: {m['score']}/100"
        + ("" if m["eligible"] else " (marked not eligible)"),
        f"Posted {m['posted']}" if m["posted"] else "",
        f"Found by Job Finder {m['found']}" if m["found"] else "",
        f"Salary: {m['salary']}" if m["salary"] else "",
        f"Link: {m['url']}" if m["url"] else "",
        _lines("Why it fits", m["why"]),
        _lines("Gaps", m["gaps"]),
        f"Why that score: {m['score_reason']}" if m["score_reason"] else "",
        f"About the company: {m['company_summary']}" if m["company_summary"] else "",
        f"Tech stack: {', '.join(m['tech_stack'])}" if m["tech_stack"] else "",
        _lines("Facts", facts),
        _lines("Questions to ask them", m["ask_them"]),
    ]
    return "\n".join(p for p in parts if p)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def documents(read: dict[str, Any]) -> list[JobDoc]:
    """What one read of Job Finder puts in the index."""
    docs: list[JobDoc] = []
    for m in read["matches"][:MAX_MATCHES]:
        title = f"{m['title']} at {m['company']}" if m["company"] else m["title"]
        text = match_text(m)
        docs.append(JobDoc(f"match/{m['id']}", _sha(text), tuple(split_text(title, text))))
    report = read.get("report")
    if report and report.get("lesson"):
        lesson = report["lesson"]
        title = f"Lesson {report['date']}" + (f": {lesson['topic']}" if lesson["topic"] else "")
        docs.append(
            JobDoc(
                f"lesson/{report['date']}",
                _sha(title + lesson["text"]),
                tuple(split_text(title, lesson["text"])),
            )
        )
    for guide in read.get("guides", []):
        body = "\n".join(
            [guide["note"], *(f"# {s['title']}\n{s['text']}" for s in guide["sections"])]
        )
        title = f"Study guide: {guide['project']}"
        docs.append(JobDoc(f"guide/{guide['project']}", _sha(body), tuple(split_note(title, body))))
    return docs


class JobsSource:
    """Job Finder's clone, as far as Chat search may see it."""

    def __init__(
        self,
        store: JobFinderStore,
        sources: Sources,
        reader: JobFinderReader | None = None,
    ) -> None:
        self._store = store
        self._sources = sources
        self._reader = reader or JobFinderReader()

    def repo(self) -> str | None:
        if not self._sources.enabled(SOURCE):
            return None
        return self._store.get()

    def commit(self, repo: str) -> str | None:
        """The clone's last fetched origin/main, without fetching."""
        try:
            out = self._reader.git(
                repo, ["rev-parse", "--verify", "--quiet", f"{REF}^{{commit}}"], GIT_TIMEOUT_S
            )
        except GitError:
            return None
        return out.decode("ascii", "replace").strip() or None

    def latest(self, repo: str) -> dict[str, Any]:
        """Everything at the last fetched origin/main, without fetching; raises JobRefused."""
        return self._reader.read(repo)

    def documents(self, repo: str) -> list[JobDoc] | None:
        """None when Job Finder can't be read (no fetched copy, no matches file)."""
        try:
            return documents(self._reader.read(repo))
        except JobRefused:
            return None
