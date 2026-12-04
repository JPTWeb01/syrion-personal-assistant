"""The Business Intelligence agent (ADR-0049, part 7i): the week's numbers, from Syrion itself.

It runs in-process like the other agents (SECURITY §4: no HTTP route proposes or executes).
Counting reads only Syrion's database and what other agents already keep in memory for the page
that loaded it, so it needs no card, uses no model and sends nothing anywhere.

It may propose one thing and nothing else (S-08): ``obsidian.create_note`` to save the numbers as
``04_Reviews/<week> Insights.md``, never overwriting. The folder must already be there.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any, Protocol

from sqlalchemy import Engine

from syrion_runtime.gateway import (
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.insights import (
    WEEK_SECONDS,
    Insights,
    agent_insights,
    application_counts,
    insights_note,
    insights_path,
    model_insights,
    project_insights,
    site_insights,
)
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.tools.notes import CREATE_TOOL, NoteRefused, check_create
from syrion_runtime.tools.project_review import week_of
from syrion_runtime.tools.vault import VaultStore
from syrion_runtime.websites.service import SiteView
from syrion_runtime.weekly_review import REVIEW_FOLDER, WeeklyReview

AGENT_ID = "insights"
PC_ONLY = " Approve it on this PC; a phone can't approve insight notes."


class InsightsRefused(NoteRefused):
    """An insights request refused: same stable codes and quoting rules as the note tools."""


class _Sites(Protocol):
    def sites(self) -> list[SiteView]: ...


class _Career(Protocol):
    def kept(self) -> Any: ...  # Applications | None


class _Reviews(Protocol):
    def last_review(self) -> WeeklyReview | None: ...


def _local_today() -> date:
    return datetime.now().astimezone().date()


class InsightsAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        engine: Engine,
        vaults: VaultStore,
        vault_reader: VaultReader,
        *,
        sites: _Sites,
        career: _Career,
        reviews: _Reviews,
        stopped: Callable[[], bool] = lambda: False,
        today: Callable[[], date] = _local_today,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._gateway = gateway
        self._engine = engine
        self._vaults = vaults
        self._reader = vault_reader
        self._sites = sites
        self._career = career
        self._reviews = reviews
        self._stopped = stopped
        self._today = today
        self._clock = clock

    def count(self) -> Insights:
        """The last 7 days, counted now. Read-only: nothing is stored."""
        today = self._today()
        since = int(self._clock()) - WEEK_SECONDS
        agents, tasks_done = agent_insights(self._engine, since)
        kept = self._career.kept()
        applications, follow_ups = (None, 0)
        if kept is not None:
            applications, follow_ups = application_counts(kept.items, today)
        review = self._reviews.last_review()
        return Insights(
            day=today,
            week=week_of(today),
            since=since,
            sites=site_insights(self._sites.sites()),
            models=model_insights(self._engine, since),
            agents=agents,
            tasks_done=tasks_done,
            applications=applications,
            follow_ups=follow_ups,
            projects=None if review is None else project_insights(review),
        )

    # -- the one proposal -----------------------------------------------------------------------

    def propose_save(self) -> PendingApproval:
        """Save this week's numbers as a new note in 04_Reviews; never overwrites."""
        if self._stopped():
            raise InsightsRefused("stopped", "Syrion is stopped; resume it first")
        vault = self._vaults.get()
        if vault is None:
            raise InsightsRefused("no_vault", "run `syrion vault set PATH` at the PC")
        if self._reader.vault() is None:
            raise InsightsRefused("source_off", "the vault is switched off in Settings")
        folder = self._reader.absolute(vault, REVIEW_FOLDER)
        if (
            folder is None
            or not os.path.isdir(folder)
            or self._reader.folder_notes(vault, REVIEW_FOLDER) is None
        ):
            raise InsightsRefused("no_reviews_folder", f"create the {REVIEW_FOLDER} folder first")
        insights = self.count()
        relative = insights_path(insights)
        target = self._reader.absolute(vault, relative)
        if target is None:
            raise InsightsRefused("invalid_path", "the note's name isn't usable")
        if os.path.lexists(target):
            raise InsightsRefused("exists", f"{relative} is already there; nothing is overwritten")
        text = insights_note(insights)
        check_create({"text": text})
        lines = text.count("\n")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=CREATE_TOOL,
                target=target,
                params={"text": text},
                scope=f"Save this week's insights: a new note {relative}",
                data_read="Syrion's own records: website checks, model use, cards and tasks",
                data_written_or_sent=(
                    f"A new note in your vault with the text shown ({lines} lines): counts and "
                    "site addresses only. Nothing leaves the PC, but Syncthing copies the note "
                    "to your phone."
                ),
                destination=f"{relative} in your vault",
                expected_result=f"New insights note {relative}",
                risks=(
                    "None beyond the new note. It is refused if this week's note exists, so "
                    "nothing is overwritten." + PC_ONLY
                ),
            )
        )

    # -- what runs once approved ---------------------------------------------------------------

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        return self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        self._gateway.cancel(pending.approval_id, reason, actor=actor)
