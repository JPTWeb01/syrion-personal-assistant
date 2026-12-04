"""The jobs agent (ADR-0031): proposes reading Job Finder's matches for the Jobs page, and since
8b-4 (ADR-0045) starting a fresh Job Finder run on GitHub.

It runs in-process, like the notes agent (SECURITY §4: no HTTP route proposes or executes). It has
two things to propose, neither with parameters: the page can't choose a folder, a repository, a
workflow, a branch or a file. The tools check the recorded clone and the source switch at proposal
and again at run.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.tools.job_finder import (
    BRANCH,
    MATCHES_PATH,
    TOOL,
    JobFinderStore,
    JobRefused,
)
from syrion_runtime.tools.job_finder_run import TOOL as RUN_TOOL
from syrion_runtime.tools.job_finder_run import WORKFLOW

AGENT_ID = "jobs"


class JobsAgent:
    def __init__(self, gateway: PermissionGateway, store: JobFinderStore) -> None:
        self._gateway = gateway
        self._store = store

    def propose_read(
        self, *, destination: str = "Only the Jobs page that asked"
    ) -> PendingApproval:
        repo = self._store.get()
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=TOOL,
                target=repo,
                params={},
                scope=f"Read Job Finder's latest matches from {repo}",
                data_read=(
                    f"git fetches the newest {BRANCH} from GitHub with your saved sign-in, then "
                    f"reads {MATCHES_PATH} from it. Your files in that folder are not changed, "
                    "and profile.json and seen.json are not read."
                ),
                data_written_or_sent=(
                    "git updates its own copy of GitHub's main inside the clone. Nothing else "
                    "is written, and nothing is sent anywhere except the fetch request to GitHub."
                ),
                destination=destination,
                expected_result="Today's brief and every match, with letters and interview notes",
                risks=(
                    "Job text comes from postings and is shown as plain text only; it can't "
                    "make Syrion do anything. Syrion never applies to a job."
                ),
            )
        )

    def propose_run(self) -> PendingApproval:
        repo = self._store.get()
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=RUN_TOOL,
                target=repo,
                params={},
                scope=f"Start Job Finder's {WORKFLOW} workflow on GitHub now",
                data_read=(
                    "Your GitHub token from Credential Manager, the clone's origin address, and "
                    "whether a run of that workflow is already queued or running."
                ),
                data_written_or_sent=(
                    f"One request to api.github.com to start {WORKFLOW} on {BRANCH}, with no "
                    "inputs. The token goes only in that request's header. Nothing on this PC "
                    "changes."
                ),
                destination="GitHub, for the repository in the clone's origin",
                expected_result=(
                    "A fresh run in GitHub Actions, usually 10 to 30 minutes. Then load the "
                    "matches again."
                ),
                risks=(
                    "The run uses Job Finder's own AI quotas on GitHub and can't be taken back "
                    "once started. Syrion starts at most 3 in 24 hours and never applies to a job."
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
