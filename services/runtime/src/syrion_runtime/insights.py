"""Weekly insights from Syrion's own records (ADR-0049, part 7i).

Everything here is counted from what Syrion already keeps, read-only, with no model:
- each website's kept checks (the last 24 per site, ADR-0039): how many were up, the average
  response time, the latest state and padlock days;
- the cloud ledger (ADR-0023) and the local model log for the last 7 days: requests and tokens per
  model, and what was charged;
- approvals of the last 7 days by agent, and how many Tasks items were marked done (ADR-0047);
- the applications as last loaded on the Applications page, counted by status (ADR-0041), and
  this week's project review, if one was made, as commits per project (ADR-0040).

Nothing new is stored: no ledger. The owner may save the numbers as a note in ``04_Reviews``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Engine, func, select

from syrion_runtime.storage.models import Approval, CloudUsage, LlmUsage, Operation
from syrion_runtime.tools.career import STATUSES, Application
from syrion_runtime.tools.notes import EDIT_TOOL
from syrion_runtime.tools.untrusted import clean_text
from syrion_runtime.websites.service import SiteView
from syrion_runtime.weekly_review import REVIEW_FOLDER, WeeklyReview

DAYS = 7
WEEK_SECONDS = DAYS * 86_400
LINE_CHARS = 200
# What an approval ended as, for the counts: decided and ran, refused by the owner, or neither.
_DONE = ("executed",)
_REFUSED = ("denied",)
_FAILED = ("failed",)


@dataclass(frozen=True, slots=True)
class SiteInsight:
    url: str
    enabled: bool
    checks: int  # the kept checks counted
    up: int  # of those, the ones that weren't down
    avg_ms: int | None  # over the checks that answered
    state: str | None  # the latest check's state
    cert_days: int | None


@dataclass(frozen=True, slots=True)
class ModelInsight:
    provider: str
    model: str
    cloud: bool
    requests: int
    errors: int
    tokens: int  # prompt and reply tokens together
    charged_micro_usd: int  # always 0 on the free tier


@dataclass(frozen=True, slots=True)
class AgentInsight:
    agent: str
    proposed: int
    executed: int
    denied: int
    failed: int


@dataclass(frozen=True, slots=True)
class ProjectInsight:
    name: str
    commits: int
    more: bool  # more commits than were read
    read: bool  # False: the repository wasn't read


@dataclass(frozen=True, slots=True)
class Insights:
    day: date
    week: str  # 2026-W49
    since: int  # Unix seconds: the start of the 7 days counted
    sites: tuple[SiteInsight, ...]
    models: tuple[ModelInsight, ...]
    agents: tuple[AgentInsight, ...]
    tasks_done: int  # Tasks items marked done through Syrion in the 7 days
    applications: dict[str, int] | None  # by status; None until the Applications page loaded
    follow_ups: int
    projects: tuple[ProjectInsight, ...] | None  # None until this week's review was made

    def public(self) -> dict[str, object]:
        return {
            "week": self.week,
            "since": self.since,
            "sites": [
                {
                    "url": s.url,
                    "enabled": s.enabled,
                    "checks": s.checks,
                    "up": s.up,
                    "avg_ms": s.avg_ms,
                    "state": s.state,
                    "cert_days": s.cert_days,
                }
                for s in self.sites
            ],
            "models": [
                {
                    "provider": m.provider,
                    "model": m.model,
                    "cloud": m.cloud,
                    "requests": m.requests,
                    "errors": m.errors,
                    "tokens": m.tokens,
                    "charged_micro_usd": m.charged_micro_usd,
                }
                for m in self.models
            ],
            "agents": [
                {
                    "agent": a.agent,
                    "proposed": a.proposed,
                    "executed": a.executed,
                    "denied": a.denied,
                    "failed": a.failed,
                }
                for a in self.agents
            ],
            "tasks_done": self.tasks_done,
            "applications": self.applications,
            "follow_ups": self.follow_ups,
            "projects": None
            if self.projects is None
            else [
                {"name": p.name, "commits": p.commits, "more": p.more, "read": p.read}
                for p in self.projects
            ],
        }


def site_insights(sites: Iterable[SiteView]) -> tuple[SiteInsight, ...]:
    out = []
    for site in sites:
        times = [c.ms for c in site.history if c.ms is not None and c.state != "down"]
        last = site.last
        out.append(
            SiteInsight(
                url=site.url,
                enabled=site.enabled,
                checks=len(site.history),
                up=sum(1 for c in site.history if c.state != "down"),
                avg_ms=round(sum(times) / len(times)) if times else None,
                state=last.state if last else None,
                cert_days=last.cert_days if last else None,
            )
        )
    return tuple(out)


def model_insights(engine: Engine, since: int) -> tuple[ModelInsight, ...]:
    """Requests and tokens per model since then: the cloud ledger and the local model log."""
    out: list[ModelInsight] = []
    with engine.connect() as c:
        cloud = c.execute(
            select(
                CloudUsage.provider,
                CloudUsage.model,
                func.count(),
                func.sum(CloudUsage.outcome == "error"),
                func.sum(CloudUsage.prompt_tokens + CloudUsage.completion_tokens),
                func.sum(CloudUsage.charged_micro_usd),
            )
            .where(CloudUsage.at >= since, CloudUsage.outcome != "reserved")
            .group_by(CloudUsage.provider, CloudUsage.model)
        )
        for provider, model, count, errors, tokens, charged in cloud:
            out.append(
                ModelInsight(
                    provider, model, True, count, int(errors or 0), int(tokens or 0), int(charged)
                )
            )
        local = c.execute(
            select(
                LlmUsage.provider,
                LlmUsage.model,
                func.count(),
                func.sum(LlmUsage.outcome == "error"),
                func.sum(LlmUsage.prompt_tokens + LlmUsage.completion_tokens),
            )
            .where(LlmUsage.at >= since, LlmUsage.provider == "ollama")
            .group_by(LlmUsage.provider, LlmUsage.model)
        )
        for provider, model, count, errors, tokens in local:
            out.append(
                ModelInsight(provider, model, False, count, int(errors or 0), int(tokens or 0), 0)
            )
    return tuple(sorted(out, key=lambda m: (-m.requests, m.provider, m.model)))


def agent_insights(engine: Engine, since: int) -> tuple[tuple[AgentInsight, ...], int]:
    """Approvals proposed since then, by agent, and the Tasks items marked done."""
    with engine.connect() as c:
        rows = list(
            c.execute(
                select(Operation.agent_id, Operation.tool, Approval.status)
                .join(Approval, Approval.operation_hash == Operation.hash)
                .where(Operation.created_at >= since)
            )
        )
    proposed: Counter[str] = Counter()
    executed: Counter[str] = Counter()
    denied: Counter[str] = Counter()
    failed: Counter[str] = Counter()
    tasks_done = 0
    for agent, tool, status in rows:
        proposed[agent] += 1
        if status in _DONE:
            executed[agent] += 1
            if agent == "productivity" and tool == EDIT_TOOL:
                tasks_done += 1
        elif status in _REFUSED:
            denied[agent] += 1
        elif status in _FAILED:
            failed[agent] += 1
    agents = tuple(
        AgentInsight(agent, proposed[agent], executed[agent], denied[agent], failed[agent])
        for agent in sorted(proposed, key=lambda a: (-proposed[a], a))
    )
    return agents, tasks_done


def application_counts(items: Sequence[Application], today: date) -> tuple[dict[str, int], int]:
    counts = dict.fromkeys((*STATUSES, "other"), 0)
    for item in items:
        counts[item.status if item.status in counts else "other"] += 1
    return counts, sum(1 for item in items if item.follow_up(today))


def project_insights(review: WeeklyReview) -> tuple[ProjectInsight, ...]:
    projects = (
        ProjectInsight(p.name, len(p.commits), p.more, p.by != "none") for p in review.projects
    )
    return tuple(sorted(projects, key=lambda p: (-p.commits, p.name)))


def _line(text: str) -> str:
    """One line for the note: no line breaks, no wiki links or embeds."""
    return clean_text(text, LINE_CHARS).replace("[[", "[ [").replace("![", "! [").replace("|", "/")


def _usd(micro: int) -> str:
    return f"${micro / 1_000_000:.2f}"


def insights_note(insights: Insights) -> str:
    """The week's numbers as a new Markdown note, tables only."""
    out = [
        "---",
        "type: insights",
        f"week: {insights.week}",
        f"created: {insights.day.isoformat()}",
        "---",
        "",
        f"# Insights {insights.week}",
        "",
        "Counted by Syrion from its own records for the 7 days before this note.",
        "",
        "## Websites",
        "",
    ]
    if insights.sites:
        out += ["| Site | Up | Average | Now | Padlock |", "|---|---|---|---|---|"]
        for s in insights.sites:
            avg = f"{s.avg_ms} ms" if s.avg_ms is not None else "-"
            cert = f"{s.cert_days} days" if s.cert_days is not None else "-"
            out.append(
                f"| {_line(s.url)} | {s.up} of {s.checks} | {avg} | {s.state or '-'} | {cert} |"
            )
    else:
        out.append("No sites are watched.")
    out += ["", "## Applications", ""]
    if insights.applications is None:
        out.append("Not loaded on the Applications page this time.")
    else:
        shown = [f"{n} {status}" for status, n in insights.applications.items() if n]
        out.append(", ".join(shown) if shown else "None.")
        if insights.follow_ups:
            out.append(f"{insights.follow_ups} to follow up.")
    out += ["", "## Work", "", f"Tasks marked done in Syrion: {insights.tasks_done}.", ""]
    if insights.projects is None:
        out.append("No weekly project review was made this week.")
    else:
        out += ["| Project | Commits |", "|---|---|"]
        for p in insights.projects:
            n = "not read" if not p.read else f"{p.commits}{'+' if p.more else ''}"
            out.append(f"| {_line(p.name)} | {n} |")
    out += ["", "## Agents", ""]
    if insights.agents:
        out += ["| Agent | Cards | Ran | Denied | Failed |", "|---|---|---|---|---|"]
        for a in insights.agents:
            out.append(f"| {a.agent} | {a.proposed} | {a.executed} | {a.denied} | {a.failed} |")
    else:
        out.append("No cards.")
    out += ["", "## Models", ""]
    if insights.models:
        out += [
            "| Model | Where | Requests | Errors | Tokens | Charged |",
            "|---|---|---|---|---|---|",
        ]
        for m in insights.models:
            where = f"cloud, {m.provider}" if m.cloud else "this PC"
            out.append(
                f"| {_line(m.model)} | {where} | {m.requests} | {m.errors} | {m.tokens} | "
                f"{_usd(m.charged_micro_usd)} |"
            )
    else:
        out.append("No model requests.")
    out.append("")
    return "\n".join(out)


def insights_path(insights: Insights) -> str:
    return f"{REVIEW_FOLDER}/{insights.week} Insights.md"
