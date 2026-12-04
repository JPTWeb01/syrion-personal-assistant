"""The study plan's read (ADR-0042, part 8b-2).

One R0 tool, ``career.read_gaps``, runs after the owner approves its card on the Applications
page. It reads Job Finder's matches at the clone's last fetched ``origin/main``, through the same
``JobFinderReader`` Chat search uses: it never fetches (that stays the Jobs page's
``jobfinder.read``), never touches the clone's working folder and never reads ``profile.json`` or
``seen.json``.

It keeps the best ``MAX_MATCHES`` eligible matches found in the last 7 days and, of each, only
its score, its "gaps" lines and its tech stack: never the company, the title, the letter or the
link. A gap line that matches a secret pattern is left out. The study guides' names come too, so
the plan can point at them. Everything is untrusted text (X3) from job postings and Job Finder's
own models, cleaned by the reader and fenced again for the local model.

It needs the Job Finder source on and its folder set at the PC.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.sources import Sources
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.job_finder import SOURCE, JobFinderReader, JobFinderStore, JobRefused

TOOL = "career.read_gaps"
DAYS = 7  # today and the 6 days before it
MAX_MATCHES = 30  # the best eligible ones found in those days
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def since_of(day: date) -> date:
    """The first day whose matches the plan looks at."""
    return day - timedelta(days=DAYS - 1)


def week_of(day: date) -> str:
    """The ISO week a day falls in, like ``2026-W49``."""
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def pick_gaps(read: dict[str, Any], since: date) -> dict[str, Any]:
    """The gaps of the best eligible matches found since that day; nothing that names a job."""
    first = since.isoformat()
    recent = [
        m
        for m in read.get("matches", [])
        if m.get("eligible") and (m.get("found") or m.get("posted") or "") >= first
    ]
    picked: list[dict[str, Any]] = []
    left_out = 0
    for match in recent[:MAX_MATCHES]:
        gaps = []
        for gap in match.get("gaps", []):
            if find_secret([gap]) is None:
                gaps.append(gap)
            else:
                left_out += 1
        picked.append(
            {
                "score": match.get("score", 0),
                "gaps": gaps,
                "tech_stack": match.get("tech_stack", []),
            }
        )
    return {
        "since": first,
        "commit": read.get("commit"),
        "committed": read.get("committed"),
        "recent": len(recent),
        "matches": picked,
        "left_out": left_out,
        "guides": [g["project"] for g in read.get("guides", []) if g.get("project")],
    }


def study_tools(
    store: JobFinderStore,
    sources: Sources,
    reader: JobFinderReader | None = None,
    today: Callable[[], date] = date.today,
) -> list[ToolSpec]:
    """``career.read_gaps``: R0, approved on the PC only."""
    reader = reader or JobFinderReader()

    def checked(operation: OperationFields) -> tuple[str, date]:
        repo = store.get()
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise JobRefused("source_off", "Job Finder is switched off in Settings")
        params = operation.params
        if set(params) != {"since"} or not isinstance(params["since"], str):
            raise JobRefused("invalid_params", "this tool takes the first day to look at")
        if not _DAY.match(params["since"]):
            raise JobRefused("invalid_params", "the first day is YYYY-MM-DD")
        try:
            since = date.fromisoformat(params["since"])
        except ValueError:
            raise JobRefused("invalid_params", "the first day is YYYY-MM-DD") from None
        if since != since_of(today()):
            raise JobRefused("stale_plan", "the week changed since this was proposed")
        if os.path.normcase(repo) != os.path.normcase(operation.target):
            raise JobRefused("moved", "Job Finder's folder changed since this was proposed")
        return repo, since

    def validate(operation: OperationFields) -> None:
        checked(operation)

    def execute(operation: OperationRequest) -> dict[str, Any]:
        repo, since = checked(operation)
        return pick_gaps(reader.read(repo), since)

    # Approved on the PC only: the plan is shown on the Applications page here.
    return [
        ToolSpec(
            TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute, local_only=True
        )
    ]
