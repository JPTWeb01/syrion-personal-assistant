"""The Developer agent (ADR-0046, part 7f): the state of the owner's code repositories.

It runs in-process like the other agents (SECURITY §4: no HTTP route proposes or executes) and has
one thing to propose, ``developer.repo_status``, with no parameters: the page can't name a folder,
a repository or a git command. The tool checks the projects folder and the switches at proposal
and again at run, and reads only through git, offline.

The last check is kept in memory for the rest of the local day. The Developer page shows it in
full (branch names and counts); the morning brief's "Repos" section shows only the names and
counts of the repositories that need a look.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.tools.project_repo import ProjectRefused, ProjectsStore
from syrion_runtime.tools.repo_status import MAX_PROJECTS, TOOL

AGENT_ID = "developer"
PC_ONLY = " Approve it on this PC; a phone can't approve repository checks."
BRIEF_ITEMS = 10


def _local_today() -> date:
    return datetime.now().astimezone().date()


class DeveloperAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        projects: ProjectsStore,
        *,
        today: Callable[[], date] = _local_today,
    ) -> None:
        self._gateway = gateway
        self._projects = projects
        self._today = today
        self._lock = threading.Lock()
        self._last: tuple[date, dict[str, Any]] | None = None

    def propose_status(self) -> PendingApproval:
        root = self._projects.get()
        if root is None:
            raise ProjectRefused("no_projects", "run `syrion projects set PATH` at the PC")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=TOOL,
                target=root,
                params={},
                scope=(
                    "Check the state of each repository a note in 03_Projects names with its "
                    "repo: line"
                ),
                data_read=(
                    f"The title and repo: line of up to {MAX_PROJECTS} open notes in 03_Projects, "
                    "and through git, offline, in each named repository: the branch, how many "
                    "files are changed or untracked, how many commits are ahead or behind as of "
                    "the last fetch, how many stashes and extra worktrees, and the last commit's "
                    "day. File names, file contents and stash messages are counted by git, never "
                    "kept. RESTRICTED notes are skipped."
                ),
                data_written_or_sent=(
                    "Nothing is written and nothing leaves the PC: git doesn't fetch, and runs "
                    "without locks, hooks or a console window. No model reads any of it."
                ),
                destination="Only the Developer page that asked",
                expected_result=(
                    "Each repository's branch and counts, with the ones that need a look first. "
                    "The brief shows only their names and counts."
                ),
                risks=(
                    "None: nothing is changed. Ahead and behind are as of your last fetch, so "
                    "they can be out of date." + PC_ONLY
                ),
            )
        )

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        return self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        self._gateway.cancel(pending.approval_id, reason, actor=actor)

    def remember(self, result: dict[str, Any]) -> None:
        """Keep the check that just ran for the rest of today."""
        with self._lock:
            self._last = (self._today(), result)

    def last_check(self) -> dict[str, Any] | None:
        """Today's last check, or None once the day has changed."""
        with self._lock:
            last = self._last
            if last is not None and last[0] != self._today():
                self._last = last = None
        return None if last is None else last[1]

    def repos_brief(self, today: date) -> dict[str, Any]:
        """The brief's "Repos" section: names and counts of the repositories that need a look."""
        with self._lock:
            last = self._last
        if last is None or last[0] != today:
            return {"state": "ok", "checked": False, "checked_at": None, "total": 0, "items": []}
        _, result = last
        repos = [r for r in result.get("repos", []) if isinstance(r, dict)]
        attention = [r for r in repos if r.get("attention")]
        return {
            "state": "ok",
            "checked": True,
            "checked_at": int(result.get("checked_at", 0)),
            "total": sum(1 for r in repos if r.get("code") is None),
            "items": [
                {
                    "name": str(r.get("name", "")),
                    "changed": int(r.get("changed") or 0),
                    "untracked": int(r.get("untracked") or 0),
                    "ahead": int(r.get("ahead") or 0),
                    "unpushed": not r.get("upstream") and bool(r.get("last_commit")),
                    "other_branch": bool(r.get("other_branch")),
                    "stashes": int(r.get("stashes") or 0),
                    "worktrees": int(r.get("worktrees") or 0),
                }
                for r in attention[:BRIEF_ITEMS]
            ],
            "more": len(attention) > BRIEF_ITEMS,
        }
