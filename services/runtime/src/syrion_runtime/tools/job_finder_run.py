"""Start a fresh Job Finder run on GitHub after the owner approves it on this PC (ADR-0045).

Job Finder's "Daily job search" workflow (``.github/workflows/daily.yml``) runs every morning and
also accepts ``workflow_dispatch``. One R2 tool, ``jobfinder.run``, asks GitHub's REST API to start
it once:

1. The repository comes from the recorded clone's ``origin``, which must be
   ``https://github.com/OWNER/REPO``; the workflow file and the branch are fixed here. The page
   chooses nothing, and no inputs are passed to the run.
2. The token is the owner's fine-grained GitHub token in Windows Credential Manager
   (``Syrion/github``, set with ``syrion keys set github`` at the PC). It is read only to put it
   in the request's header, and is never logged, stored elsewhere or shown.
3. If a run of that workflow is already queued or running, nothing is started. At most
   ``MAX_STARTS`` runs are started in any 24 hours, counted from the audit log, so Job Finder's free
   AI quotas aren't used up by repeated starts.

Only ``https://api.github.com`` is contacted, with no proxy from the environment and no redirects.
GitHub's own error text and the token never reach the dashboard; only a short code does. The tool
is ``local_only``: a paired phone can neither propose nor approve it. Job Finder's run itself
happens in GitHub Actions, outside Syrion's gateway (THREAT_MODEL T-24).
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx2
from sqlalchemy import Engine, func, select

from syrion_runtime import credentials
from syrion_runtime.audit.chain import append_event
from syrion_runtime.credentials import KeyStoreError
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.sources import Sources
from syrion_runtime.storage.models import AuditEvent
from syrion_runtime.tools.job_finder import (
    BRANCH,
    GIT_TIMEOUT_S,
    SOURCE,
    GitError,
    GitRunner,
    JobFinderStore,
    JobRefused,
    run_git,
)

TOOL = "jobfinder.run"
KEY = "github"  # Syrion/github in Credential Manager
WORKFLOW = "daily.yml"
API = "https://api.github.com"
STARTED_EVENT = "jobfinder.run_started"
MAX_STARTS = 3
WINDOW_S = 24 * 60 * 60
TIMEOUT_S = 15.0
ACTOR = "jobs"

_ORIGIN = re.compile(
    r"^https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$"
)
_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "syrion-runtime",
}


def _now() -> datetime:
    return datetime.now(UTC)


def github_repo(origin: str) -> str:
    """``OWNER/REPO`` from a GitHub https origin; refused for anything else, without quoting it."""
    found = _ORIGIN.match(origin.strip())
    if found is None or found.group(2) in (".", ".."):
        raise JobRefused("not_github", "the clone's origin must be https://github.com/OWNER/REPO")
    return f"{found.group(1)}/{found.group(2)}"


def runs_page(repo: str) -> str:
    """The workflow's runs on GitHub, for the owner to watch."""
    return f"https://github.com/{repo}/actions/workflows/{WORKFLOW}"


def _problem(status: int) -> JobRefused:
    """A short code for GitHub's answer. Its body stays out of the message."""
    if status == 401:
        return JobRefused("github_key_rejected", "GitHub refused the token: it may have expired")
    if status == 403:
        return JobRefused(
            "github_forbidden", "the token can't start workflows there, or GitHub is limiting it"
        )
    if status == 404:
        return JobRefused("github_not_found", "GitHub can't find that repository or workflow")
    if status == 422:
        return JobRefused("github_refused", "GitHub wouldn't start the workflow")
    return JobRefused("github_error", f"GitHub answered {status}")


class GitHubActions:
    """The two calls this tool makes to GitHub's REST API, with the token in the header only."""

    def __init__(
        self, *, transport: httpx2.BaseTransport | None = None, timeout_s: float = TIMEOUT_S
    ) -> None:
        self._transport = transport
        self._timeout = timeout_s

    def _request(
        self, method: str, path: str, token: str, body: dict[str, Any] | None = None
    ) -> httpx2.Response:
        # trust_env=False: no proxy from the environment sees the token; no redirects followed.
        with httpx2.Client(
            base_url=API,
            timeout=self._timeout,
            transport=self._transport,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            try:
                return client.request(
                    method,
                    path,
                    json=body,
                    headers={**_HEADERS, "Authorization": f"Bearer {token}"},
                )
            except httpx2.TimeoutException:
                raise JobRefused("github_timeout", "GitHub didn't answer in time") from None
            except httpx2.TransportError:
                raise JobRefused("github_offline", "couldn't reach GitHub") from None

    def busy(self, repo: str, token: str) -> bool:
        """Whether a run of the workflow is queued or running now."""
        for status in ("queued", "in_progress"):
            answer = self._request(
                "GET",
                f"/repos/{repo}/actions/workflows/{WORKFLOW}/runs?status={status}&per_page=1",
                token,
            )
            if answer.status_code != 200:
                raise _problem(answer.status_code)
            try:
                count = answer.json().get("total_count")
            except (ValueError, AttributeError):
                raise JobRefused("github_error", "GitHub's answer can't be read") from None
            if not isinstance(count, int):
                raise JobRefused("github_error", "GitHub's answer can't be read")
            if count > 0:
                return True
        return False

    def dispatch(self, repo: str, token: str) -> None:
        """Ask GitHub to start the workflow on the branch. No inputs are passed."""
        answer = self._request(
            "POST",
            f"/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches",
            token,
            {"ref": BRANCH},
        )
        if answer.status_code not in (200, 204):
            raise _problem(answer.status_code)


class JobFinderRun:
    """Checks and starts a run; the gateway calls ``validate`` and ``execute``."""

    def __init__(
        self,
        engine: Engine,
        store: JobFinderStore,
        sources: Sources,
        *,
        github: GitHubActions | None = None,
        git: GitRunner = run_git,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._engine = engine
        self._store = store
        self._sources = sources
        self._github = github or GitHubActions()
        self._git = git
        self._clock = clock
        self._lock = threading.Lock()

    def key_set(self) -> bool:
        try:
            return credentials.default_key_store().get(KEY) is not None
        except KeyStoreError:
            return False

    def repo_for(self, target: str) -> tuple[str, str]:
        """The clone and its GitHub ``OWNER/REPO``, checked again each time."""
        repo = self._store.get()
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        if not self._sources.enabled(SOURCE):
            raise JobRefused("source_off", "Job Finder is switched off in Settings")
        if target != repo:
            raise JobRefused("moved", "Job Finder's folder changed since this was proposed")
        try:
            origin = self._git(repo, ["remote", "get-url", "origin"], GIT_TIMEOUT_S)
        except GitError:
            raise JobRefused("not_github", "the clone has no origin") from None
        return repo, github_repo(origin.decode("utf-8", "replace"))

    def _token(self) -> str:
        try:
            key = credentials.default_key_store().get(KEY)
        except KeyStoreError:
            key = None
        if key is None:
            raise JobRefused("no_github_key", "run `syrion keys set github` at the PC")
        return key.reveal()

    def started_recently(self) -> int:
        since = int(self._clock().timestamp()) - WINDOW_S
        with self._engine.connect() as connection:
            return int(
                connection.execute(
                    select(func.count())
                    .select_from(AuditEvent)
                    .where(AuditEvent.type == STARTED_EVENT, AuditEvent.ts > since)
                ).scalar_one()
            )

    def _check_limit(self) -> None:
        if self.started_recently() >= MAX_STARTS:
            raise JobRefused(
                "run_limit", f"{MAX_STARTS} runs were already started in the last 24 hours"
            )

    def validate(self, operation: OperationFields) -> None:
        if operation.params:
            raise JobRefused("invalid_params", "this tool takes no parameters")
        self.repo_for(operation.target)
        self._token()
        self._check_limit()

    def execute(self, operation: OperationRequest) -> dict[str, Any]:
        _, github = self.repo_for(operation.target)
        token = self._token()
        with self._lock:
            self._check_limit()
            if self._github.busy(github, token):
                raise JobRefused("run_going", "a Job Finder run is already queued or running")
            self._github.dispatch(github, token)
            with self._engine.begin() as connection:
                append_event(
                    connection,
                    ts=int(self._clock().timestamp()),
                    type=STARTED_EVENT,
                    actor=ACTOR,
                    data={"repo": github, "workflow": WORKFLOW},
                )
        return {
            "started": True,
            "repo": github,
            "workflow": WORKFLOW,
            "branch": BRANCH,
            "runs_url": runs_page(github),
        }


def job_finder_run_tools(run: JobFinderRun) -> list[ToolSpec]:
    return [
        ToolSpec(
            TOOL,
            RiskTier.R2,
            reversible=False,  # a started run can't be taken back
            validate=run.validate,
            execute=run.execute,
            local_only=True,
        )
    ]
