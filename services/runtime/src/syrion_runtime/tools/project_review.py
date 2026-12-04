"""The weekly project review's read (ADR-0040, part 7e).

One R0 tool, ``projects.review``, runs after the owner approves its card on the Notes page. For
each note directly in ``03_Projects`` (skipping notes marked done or archived, RESTRICTED notes
and hidden folders, as the brief reads them), it takes:

- the note's title and the first open item under its "Next" heading, and
- when the note has a ``repo:`` line, the subjects of the commits of the last 7 days in that
  repository, read through git from its last commit (``HEAD``), at most ``MAX_COMMITS``.

Only commit messages are read: never the working folder, never a file, never the network (git
runs offline, without hooks, a shell or a console window, like ``projects.read_repo``). A subject
that matches a secret pattern is left out, and the result counts it. Everything read is untrusted
text (X3): cleaned, capped and later fenced as data for the local model that summarises it.

It needs the vault source and the code source on, and the projects folder set at the PC.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from syrion_runtime.brief.sections import FINISHED, PROJECTS, frontmatter, next_item, stem, title
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.job_finder import GIT_TIMEOUT_S, GitError
from syrion_runtime.tools.project_repo import (
    SOURCE,
    SUBJECT_CHARS,
    ProjectRefused,
    ProjectsStore,
    RepoReader,
    repo_line,
)
from syrion_runtime.tools.untrusted import clean_text

TOOL = "projects.review"
DAYS = 7  # today and the 6 days before it
MAX_COMMITS = 50  # per repository; the count says when there were more
MAX_PROJECTS = 20
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def week_of(day: date) -> str:
    """The ISO week a day falls in, like ``2026-W49``."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def since_of(day: date) -> date:
    """The first day the review looks at."""
    return day - timedelta(days=DAYS - 1)


def _commits(reader: RepoReader, repo: str, since: date) -> tuple[list[dict[str, str]], int, bool]:
    """The commits since that day: (short hash, date and subject; how many were left out
    because they looked like a key; whether there were more than ``MAX_COMMITS``)."""
    try:
        reader.git(repo, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], 10)
    except GitError:
        return [], 0, False
    try:
        out = reader.git(
            repo,
            [
                "log",
                f"-{MAX_COMMITS + 1}",
                "--no-merges",
                "--no-color",
                f"--since={since.isoformat()}T00:00:00",
                "--format=%h%x1f%cs%x1f%s%x1e",
                "HEAD",
            ],
            GIT_TIMEOUT_S,
        )
    except GitError:
        return [], 0, False
    records = [r for r in out.decode("utf-8", "replace").split("\x1e") if r.strip()]
    more = len(records) > MAX_COMMITS
    commits: list[dict[str, str]] = []
    secret = 0
    for record in records[:MAX_COMMITS]:
        fields = record.strip().split("\x1f")
        if len(fields) != 3:
            continue
        short, day, subject = fields
        if find_secret([subject]) is not None:
            secret += 1
            continue
        commits.append(
            {
                "commit": clean_text(short, 12),
                "date": clean_text(day, 10),
                "subject": clean_text(subject, SUBJECT_CHARS),
            }
        )
    return commits, secret, more


def read_review(
    vault_reader: VaultReader, root: str, repos: RepoReader, since: date
) -> dict[str, Any]:
    """Every open project note's name, Next item and, with a repo: line, its week of commits."""
    vault = vault_reader.vault()
    if vault is None:
        raise ProjectRefused("source_off", "the vault is switched off in Settings")
    listed = vault_reader.folder_notes(vault, PROJECTS)
    if listed is None:
        raise ProjectRefused("no_projects_folder", f"the vault has no {PROJECTS} folder")
    projects: list[dict[str, Any]] = []
    more = False
    for path in listed:
        note = vault_reader.read(vault, path)
        if note is None:
            continue
        status = frontmatter(note.text).get("status", "").casefold()
        if status in FINISHED:
            continue
        if len(projects) >= MAX_PROJECTS:
            more = True
            break
        item: dict[str, Any] = {
            "note": path,
            "name": title(note.text, clean_text(stem(path), 120)),
            "next": next_item(note.text),
            "repo": None,
            "code": None,  # why the repository wasn't read, or None
            "commits": [],
            "left_out": 0,
            "more": False,
        }
        value = repo_line(note.text)
        if value is None:
            item["code"] = "no_repo_line"
            projects.append(item)
            continue
        item["repo"] = clean_text(value, 200)
        try:
            repo = repos.resolve(root, value)
        except ProjectRefused as refused:
            item["code"] = refused.code
            projects.append(item)
            continue
        commits, left_out, extra = _commits(repos, repo, since)
        item.update(commits=commits, left_out=left_out, more=extra)
        projects.append(item)
    return {"since": since.isoformat(), "projects": projects, "more": more}


def review_tools(
    store: ProjectsStore,
    sources: Sources,
    vault_reader: VaultReader,
    reader: RepoReader | None = None,
    today: Callable[[], date] = date.today,
) -> list[ToolSpec]:
    repos = reader or RepoReader()

    def checked(operation: OperationFields) -> tuple[str, date]:
        root = store.get()
        if root is None:
            raise ProjectRefused("no_projects", "run `syrion projects set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise ProjectRefused("code_off", "Code projects are switched off in Settings")
        if vault_reader.vault() is None:
            raise ProjectRefused("source_off", "the vault is switched off in Settings")
        params = operation.params
        if set(params) != {"since"} or not isinstance(params["since"], str):
            raise ProjectRefused("invalid_params", "this tool takes the first day to look at")
        if not _DAY.match(params["since"]):
            raise ProjectRefused("invalid_params", "the first day is YYYY-MM-DD")
        try:
            since = date.fromisoformat(params["since"])
        except ValueError:
            raise ProjectRefused("invalid_params", "the first day is YYYY-MM-DD") from None
        if since != since_of(today()):
            raise ProjectRefused("stale_review", "the week changed since this was proposed")
        if os.path.normcase(root) != os.path.normcase(operation.target):
            raise ProjectRefused(
                "repo_moved", "the projects folder changed since this was proposed"
            )
        return root, since

    def validate(operation: OperationFields) -> None:
        checked(operation)

    def execute(operation: OperationRequest) -> dict[str, Any]:
        root, since = checked(operation)
        return read_review(vault_reader, root, repos, since)

    # Approved on the PC only, as ADR-0040 says: the commits are shown on the Notes page here.
    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]
