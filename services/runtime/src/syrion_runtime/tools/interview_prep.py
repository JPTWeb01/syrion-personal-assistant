"""The interview prep page's read (ADR-0043, part 8b-3).

One R0 tool, ``career.read_prep``, runs after the owner approves its card on the Applications
page, for one application logged from a Job Finder match whose status is "interview". It reads:

- that one match, by its id, from Job Finder's matches at the clone's last fetched ``origin/main``
  through the same ``JobFinderReader`` the Jobs page uses: it never fetches, never touches the
  clone's working folder and never reads ``profile.json`` or ``seen.json``;
- of Job Finder's study guides, the titles of the sections that mention a tech in that job's
  stack;
- of the notes directly in ``03_Projects`` (read as Chat search reads notes, so RESTRICTED notes
  are skipped, as are finished ones), the name, status and "Next" item of those that mention a
  tech in the stack, and which techs. The vault is optional: with it off, no projects are shown.

No model is used. Everything is untrusted text (X3): cleaned by the readers, matched by Syrion
itself and shown as plain text on this PC only.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from syrion_runtime.brief.sections import FINISHED, PROJECTS, frontmatter, next_item, stem, title
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.career import file_name
from syrion_runtime.tools.job_finder import SOURCE, JobFinderReader, JobFinderStore, JobRefused
from syrion_runtime.tools.untrusted import clean_text

TOOL = "career.read_prep"
PREP_FOLDER = "02_Areas/Career/Interviews"
MAX_PROJECT_NOTES = 50  # project notes looked at
MAX_PROJECTS = 5  # shown, the ones mentioning the most of the stack
MAX_GUIDES = 5
MAX_GUIDE_SECTIONS = 3
MAX_TECHS = 30
LINE_CHARS = 600
_JOB_ID = re.compile(r"^[^\x00-\x1f\x7f]{1,200}$")
SHORT = 3  # a tech this short ("Go", "AWS") must match its case exactly


def tech_terms(stack: Iterable[str]) -> list[str]:
    """The stack's names, once each and at least two characters long."""
    terms: list[str] = []
    seen: set[str] = set()
    for item in stack:
        term = clean_text(item, 80)
        if len(term) >= 2 and term.casefold() not in seen:
            seen.add(term.casefold())
            terms.append(term)
    return terms[:MAX_TECHS]


def _pattern(term: str) -> re.Pattern[str]:
    flags = 0 if len(term) <= SHORT else re.IGNORECASE
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", flags)


def mentioned(text: str, terms: Sequence[str]) -> list[str]:
    """The terms the text names as whole words; short ones only in their exact case."""
    return [term for term in terms if _pattern(term).search(text)]


def matching_projects(reader: VaultReader, terms: Sequence[str]) -> list[dict[str, Any]] | None:
    """The project notes that mention the most of the stack; None when the vault can't be read."""
    vault = reader.vault()
    if vault is None:
        return None
    listed = reader.folder_notes(vault, PROJECTS)
    if listed is None:
        return []
    found: list[dict[str, Any]] = []
    for path in listed[:MAX_PROJECT_NOTES]:
        note = reader.read(vault, path)
        if note is None:
            continue
        status = frontmatter(note.text).get("status", "").casefold()
        if status in FINISHED:
            continue
        techs = mentioned(note.text, terms)
        if techs:
            found.append(
                {
                    "note": path,
                    "name": title(note.text, clean_text(stem(path), 120)),
                    "status": clean_text(status, 40) or None,
                    "next": next_item(note.text),
                    "techs": techs,
                }
            )
    found.sort(key=lambda p: (-len(p["techs"]), p["name"].casefold()))
    return found[:MAX_PROJECTS]


def matching_guides(guides: Iterable[dict[str, Any]], terms: Sequence[str]) -> list[dict[str, Any]]:
    """Each guide's sections that mention a tech in the stack, by title."""
    found: list[dict[str, Any]] = []
    for guide in guides:
        sections = [
            s["title"]
            for s in guide.get("sections", [])
            if mentioned(f"{s.get('title', '')}\n{s.get('text', '')}", terms)
        ]
        if sections and guide.get("project"):
            found.append({"project": guide["project"], "sections": sections[:MAX_GUIDE_SECTIONS]})
        if len(found) == MAX_GUIDES:
            break
    return found


def pick_prep(
    read: dict[str, Any],
    job_id: str,
    projects_for: Callable[[Sequence[str]], list[dict[str, Any]] | None],
) -> dict[str, Any]:
    """What the prep page shows for one match; refused when the match is no longer there."""
    match = next((m for m in read.get("matches", []) if m.get("id") == job_id), None)
    if match is None:
        raise JobRefused("gone", "Job Finder no longer has that match")
    terms = tech_terms(match.get("tech_stack", []))
    projects = projects_for(terms)
    return {
        "commit": read.get("commit"),
        "committed": read.get("committed"),
        "job": {
            "id": match["id"],
            "title": match.get("title", ""),
            "company": match.get("company", ""),
            "location": match.get("location", ""),
            "url": match.get("url"),
            "score": match.get("score", 0),
            "company_summary": match.get("company_summary", ""),
            "facts": match.get("facts", []),
            "tech_stack": match.get("tech_stack", []),
            "why": match.get("why", []),
            "gaps": match.get("gaps", []),
            "questions": match.get("questions", []),
            "ask_them": match.get("ask_them", []),
        },
        "vault": projects is not None,
        "projects": projects or [],
        "guides": matching_guides(read.get("guides", []), terms),
    }


def prep_tools(
    store: JobFinderStore,
    sources: Sources,
    vault_reader: VaultReader,
    reader: JobFinderReader | None = None,
) -> list[ToolSpec]:
    """``career.read_prep``: R0, approved on the PC only."""
    reader = reader or JobFinderReader()

    def checked(operation: OperationFields) -> tuple[str, str]:
        repo = store.get()
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise JobRefused("source_off", "Job Finder is switched off in Settings")
        params = operation.params
        job_id = params.get("job_id")
        if set(params) != {"job_id"} or not isinstance(job_id, str) or not _JOB_ID.match(job_id):
            raise JobRefused("invalid_params", "this tool takes one Job Finder match's id")
        if os.path.normcase(repo) != os.path.normcase(operation.target):
            raise JobRefused("moved", "Job Finder's folder changed since this was proposed")
        return repo, job_id

    def validate(operation: OperationFields) -> None:
        checked(operation)

    def execute(operation: OperationRequest) -> dict[str, Any]:
        repo, job_id = checked(operation)
        return pick_prep(
            reader.read(repo), job_id, lambda terms: matching_projects(vault_reader, terms)
        )

    # Approved on the PC only: the page names a company and shows private notes.
    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]


# -- the prep kept in memory, and its note ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Prep:
    path: str  # the application note it is for
    company: str
    role: str
    day: date
    read: dict[str, Any]  # what career.read_prep returned
    study: tuple[str, ...]  # this week's study plan topics that touch the stack


def study_topics(topics: Iterable[str], stack: Iterable[str]) -> tuple[str, ...]:
    """The plan's topics that name a tech in the stack, or are named in it."""
    terms = tech_terms(stack)
    return tuple(
        topic
        for topic in topics
        if mentioned(topic, terms) or any(mentioned(term, [topic]) for term in terms)
    )


def _line(text: object, limit: int = LINE_CHARS) -> str:
    """One line for the note: no line breaks, no wiki links or embeds the text didn't mean."""
    return clean_text(text, limit).replace("[[", "[ [").replace("![", "! [")


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "/").replace('"', "'") + '"'


def prep_path(prep: Prep) -> str:
    return f"{PREP_FOLDER}/{file_name(prep.company, prep.role)}"


def prep_note(prep: Prep) -> str:
    """The prep as a new Markdown note: plain lines, a checkbox per question."""
    job = prep.read["job"]
    out = [
        "---",
        "type: interview-prep",
        f"company: {_quoted(_line(prep.company, 120))}",
        f"role: {_quoted(_line(prep.role, 120))}",
        f"job_id: {_quoted(_line(job['id'], 200))}",
        f"created: {prep.day.isoformat()}",
        "---",
        "",
        f"# Interview prep: {_line(' - '.join(p for p in (prep.company, prep.role) if p), 250)}",
        "",
    ]
    if job.get("url"):
        out.extend([f"Job posting: {_line(job['url'], 2000)}", ""])
    out.append("From Job Finder's research. Check the facts before you rely on them.")
    out.append("")
    summary = [line for line in str(job.get("company_summary") or "").splitlines() if line.strip()]
    if summary or job.get("facts"):
        out.extend(["## The company", ""])
        out.extend(_line(line) for line in summary)
        if summary:
            out.append("")
        for fact in job.get("facts", []):
            source = f" ({_line(fact['source'], 2000)})" if fact.get("source") else ""
            out.append(f"- {_line(fact['fact'])}{source}")
        if job.get("facts"):
            out.append("")
    if job.get("tech_stack"):
        out.extend(["## Tech stack", "", _line(", ".join(job["tech_stack"]), 2000), ""])
    if job.get("questions"):
        out.extend(["## Questions they may ask", ""])
        for question in job["questions"]:
            kind = f"({_line(question['type'], 40)}) " if question.get("type") else ""
            out.append(f"- [ ] {kind}{_line(question['question'])}")
            out.extend(f"    - {_line(point)}" for point in question.get("talking_points", []))
        out.append("")
    if job.get("ask_them"):
        out.extend(["## Questions to ask them", ""])
        out.extend(f"- [ ] {_line(q)}" for q in job["ask_them"])
        out.append("")
    if job.get("gaps"):
        out.extend(["## Gaps to be ready for", ""])
        out.extend(f"- {_line(gap)}" for gap in job["gaps"])
        out.append("")
    projects = prep.read.get("projects", [])
    if projects:
        out.extend(["## Your projects to talk about", ""])
        for project in projects:
            techs = ", ".join(project["techs"])
            out.append(f"- {_line(project['name'], 120)}: {_line(techs, 400)}")
        out.append("")
    guides = prep.read.get("guides", [])
    if guides or prep.study:
        out.extend(["## Study", ""])
        for guide in guides:
            out.append(
                f"- Guide {_line(guide['project'], 100)}: {_line(', '.join(guide['sections']))}"
            )
        out.extend(f"- This week's study plan: {_line(topic, 60)}" for topic in prep.study)
        out.append("")
    out.extend(["## My answers", "", ""])
    return "\n".join(out)
