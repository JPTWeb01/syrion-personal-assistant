"""The Developer agent's repo check (ADR-0046, part 7f).

One R0 tool, ``developer.repo_status``, runs after the owner approves its card on the Developer
page, on the PC only. For each note directly in ``03_Projects`` with a ``repo:`` line (skipping
notes marked done or archived, RESTRICTED notes and hidden folders, as the weekly review reads
them), it asks the repository's own git, offline:

- which branch is checked out, and whether it is the default one (``main`` or ``master``, or what
  ``origin/HEAD`` names),
- **how many** tracked files are changed and how many untracked ones there are,
- how many commits the branch is ahead of and behind its upstream, as of the last fetch,
- how many stashes and extra worktrees there are, and
- the day of the last commit.

Only counts leave git: file names, stash messages and worktree paths are read by git and counted,
never kept or shown. Nothing is written: git runs with optional locks off, so ``status`` doesn't
even refresh the index, and with no transport, no hooks, no fsmonitor, no shell and no console
window, like every other read of a repository. No model sees any of it.

It needs the vault source and the code source on, and the projects folder set at the PC.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from syrion_runtime.brief.sections import FINISHED, PROJECTS, frontmatter, stem, title
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.job_finder import GIT_TIMEOUT_S, GitError
from syrion_runtime.tools.project_repo import (
    SOURCE,
    ProjectRefused,
    ProjectsStore,
    RepoReader,
    repo_line,
)
from syrion_runtime.tools.untrusted import clean_text

TOOL = "developer.repo_status"
MAX_PROJECTS = 20
BRANCH_CHARS = 120
DEFAULT_BRANCHES = ("main", "master")


def _now() -> datetime:
    return datetime.now(UTC)


def _branch_name(raw: str) -> str:
    """A branch name to show: cleaned, and hidden if it looks like a key."""
    if find_secret([raw]) is not None:
        return "(hidden)"
    return clean_text(raw, BRANCH_CHARS)


def parse_status(out: bytes) -> dict[str, Any]:
    """``git status --porcelain=v2 --branch -z`` as counts. Paths are counted, never kept."""
    branch: str | None = None
    detached = False
    upstream = False
    ahead: int | None = None
    behind: int | None = None
    changed = 0
    untracked = 0
    conflicts = 0
    records = out.decode("utf-8", "replace").split("\0")
    skip = False
    for record in records:
        if skip:  # a rename's original path follows it as its own record
            skip = False
            continue
        if not record:
            continue
        if record.startswith("# branch.head "):
            head = record[len("# branch.head ") :]
            if head == "(detached)":
                detached = True
            else:
                branch = head
        elif record.startswith("# branch.upstream "):
            upstream = True
        elif record.startswith("# branch.ab "):
            parts = record[len("# branch.ab ") :].split()
            if len(parts) == 2 and parts[0][1:].isdigit() and parts[1][1:].isdigit():
                ahead, behind = int(parts[0][1:]), int(parts[1][1:])
        elif record.startswith("1 "):
            changed += 1
        elif record.startswith("2 "):
            changed += 1
            skip = True
        elif record.startswith("u "):
            conflicts += 1
        elif record.startswith("? "):
            untracked += 1
    return {
        "branch": branch,
        "detached": detached,
        "upstream": upstream,
        "ahead": ahead if upstream else None,
        "behind": behind if upstream else None,
        "changed": changed + conflicts,
        "conflicts": conflicts,
        "untracked": untracked,
    }


def _count(reader: RepoReader, repo: str, args: list[str]) -> int:
    try:
        out = reader.git(repo, args, GIT_TIMEOUT_S)
    except GitError:
        return 0
    text = out.decode("ascii", "replace").strip()
    return int(text) if text.isdigit() else 0


def _default_branch(reader: RepoReader, repo: str) -> str | None:
    """What origin/HEAD names, or main or master if one exists here, or None."""
    try:
        out = reader.git(repo, ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], 10)
        ref = out.decode("utf-8", "replace").strip()
        if ref.startswith("refs/remotes/origin/"):
            return ref[len("refs/remotes/origin/") :]
    except GitError:
        pass
    for name in DEFAULT_BRANCHES:
        try:
            reader.git(repo, ["rev-parse", "--verify", "--quiet", f"refs/heads/{name}"], 10)
            return name
        except GitError:
            continue
    return None


def read_repo_status(reader: RepoReader, repo: str) -> dict[str, Any]:
    """One repository's counts, or ``{"code": ...}`` when git couldn't say."""
    try:
        out = reader.git(
            repo,
            [
                "status",
                "--porcelain=v2",
                "--branch",
                "-z",
                "--no-renames",
                "--ignore-submodules=all",
            ],
            GIT_TIMEOUT_S,
        )
    except GitError as error:
        return {"code": "git_timeout" if error.timed_out else "git_failed"}
    status = parse_status(out)
    default = _default_branch(reader, repo)
    raw_branch = status.pop("branch")
    try:
        last = reader.git(repo, ["log", "-1", "--format=%cs", "HEAD"], 10)
        last_commit: str | None = clean_text(last.decode("ascii", "replace").strip(), 10) or None
    except GitError:
        last_commit = None  # no commits yet
    stashes = _count(reader, repo, ["rev-list", "--walk-reflogs", "--count", "refs/stash"])
    try:
        listing = reader.git(repo, ["worktree", "list", "--porcelain"], GIT_TIMEOUT_S)
        worktrees = max(
            0,
            sum(
                1
                for line in listing.decode("utf-8", "replace").splitlines()
                if line.startswith("worktree ")
            )
            - 1,
        )
    except GitError:
        worktrees = 0
    other_branch = status["detached"] or (
        raw_branch is not None and default is not None and raw_branch != default
    )
    return {
        **status,
        "branch": _branch_name(raw_branch) if raw_branch is not None else None,
        "default_branch": _branch_name(default) if default is not None else None,
        "other_branch": bool(other_branch),
        "stashes": stashes,
        "worktrees": worktrees,
        "last_commit": last_commit,
        "code": None,
    }


def needs_attention(item: dict[str, Any]) -> bool:
    """Whether a checked repository has unfinished work: uncommitted, unpushed, never pushed,
    on another branch, stashed or in an extra worktree. Being behind isn't unfinished work."""
    if item.get("code") is not None:
        return False
    return bool(
        item.get("changed")
        or item.get("untracked")
        or item.get("ahead")
        or item.get("other_branch")
        or item.get("stashes")
        or item.get("worktrees")
        or (item.get("last_commit") and item.get("branch") and not item.get("upstream"))
    )


def check_repos(
    vault_reader: VaultReader,
    root: str,
    reader: RepoReader,
    clock: Callable[[], datetime] = _now,
) -> dict[str, Any]:
    """Every open project note with a repo: line, and its repository's counts."""
    vault = vault_reader.vault()
    if vault is None:
        raise ProjectRefused("source_off", "the vault is switched off in Settings")
    listed = vault_reader.folder_notes(vault, PROJECTS)
    if listed is None:
        raise ProjectRefused("no_projects_folder", f"the vault has no {PROJECTS} folder")
    repos: list[dict[str, Any]] = []
    without_repo = 0
    more = False
    for path in listed:
        note = vault_reader.read(vault, path)
        if note is None:
            continue
        status = frontmatter(note.text).get("status", "").casefold()
        if status in FINISHED:
            continue
        value = repo_line(note.text)
        if value is None:
            without_repo += 1
            continue
        if len(repos) >= MAX_PROJECTS:
            more = True
            break
        item: dict[str, Any] = {
            "note": path,
            "name": title(note.text, clean_text(stem(path), 120)),
            "repo": clean_text(value, 200),
        }
        try:
            folder = reader.resolve(root, value)
        except ProjectRefused as refused:
            item["code"] = refused.code
            item["attention"] = False
            repos.append(item)
            continue
        item.update(read_repo_status(reader, folder))
        item["attention"] = needs_attention(item)
        repos.append(item)
    return {
        "checked_at": int(clock().timestamp()),
        "repos": repos,
        "without_repo": without_repo,
        "more": more,
    }


def repo_status_tools(
    store: ProjectsStore,
    sources: Sources,
    vault_reader: VaultReader,
    reader: RepoReader | None = None,
    clock: Callable[[], datetime] = _now,
) -> list[ToolSpec]:
    repos = reader or RepoReader()

    def checked(operation: OperationFields) -> str:
        root = store.get()
        if root is None:
            raise ProjectRefused("no_projects", "run `syrion projects set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise ProjectRefused("code_off", "Code projects are switched off in Settings")
        if vault_reader.vault() is None:
            raise ProjectRefused("source_off", "the vault is switched off in Settings")
        if operation.params:
            raise ProjectRefused("invalid_params", "this tool takes no parameters")
        if os.path.normcase(root) != os.path.normcase(operation.target):
            raise ProjectRefused(
                "repo_moved", "the projects folder changed since this was proposed"
            )
        return root

    def validate(operation: OperationFields) -> None:
        checked(operation)

    def execute(operation: OperationRequest) -> dict[str, Any]:
        return check_repos(vault_reader, checked(operation), repos, clock)

    # Approved on the PC only, like the weekly review (ADR-0040): the Developer page is PC-only.
    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]
