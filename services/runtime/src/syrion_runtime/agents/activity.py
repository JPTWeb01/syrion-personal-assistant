"""What each agent has been doing, for the Agent center (ADR-0036). Read-only.

An agent's tasks are its approvals (what it proposed, through the gateway) and its own audit
events: refused proposals and, for the brief, each build. Only ids, tool names, statuses, times
and reason codes are read, never parameters or content.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from sqlalchemy import Engine, func, select

from syrion_runtime.gateway.status import ApprovalStatus
from syrion_runtime.storage.models import Approval, AuditEvent, Operation

RECENT = 10
WINDOW_S = 30 * 24 * 3600  # the counts cover the last 30 days
OWN_EVENTS = ("operation.refused", "brief.built")
FAILED = (ApprovalStatus.FAILED.value,)


@dataclass(frozen=True, slots=True)
class Task:
    at: int
    kind: str  # "approval", "refused" or "brief"
    tool: str | None
    status: str  # an approval's status, a refusal's code, or "built"
    reason: str | None


@dataclass(frozen=True, slots=True)
class Activity:
    pending: int = 0
    last_active: int | None = None
    counts: dict[str, int] = field(default_factory=dict)
    recent: tuple[Task, ...] = ()
    errors: int = 0


def _data(raw: str) -> dict[str, object]:
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _event_task(ts: int, type_: str, raw: str) -> Task:
    data = _data(raw)
    if type_ == "brief.built":
        failed = [k for k, v in data.items() if v == "error"]
        return Task(ts, "brief", None, "built", ",".join(sorted(failed)) or None)
    tool = data.get("tool")
    code = data.get("code")
    return Task(
        ts,
        "refused",
        tool if isinstance(tool, str) else None,
        code if isinstance(code, str) else "refused",
        None,
    )


def activity(engine: Engine, agent_id: str, now: int) -> Activity:
    since = now - WINDOW_S
    with engine.connect() as connection:
        pending = connection.execute(
            select(func.count())
            .select_from(Approval)
            .where(
                Approval.agent_id == agent_id,
                Approval.status == ApprovalStatus.PENDING.value,
                Approval.expires_at > now,
            )
        ).scalar_one()
        counts: dict[str, int] = {}
        for status, count in connection.execute(
            select(Approval.status, func.count())
            .where(Approval.agent_id == agent_id, Approval.updated_at >= since)
            .group_by(Approval.status)
        ).all():
            counts[status] = count
        approvals = connection.execute(
            select(Approval.updated_at, Approval.status, Approval.reason, Operation.tool)
            .join(Operation, Operation.hash == Approval.operation_hash)
            .where(Approval.agent_id == agent_id)
            .order_by(Approval.updated_at.desc())
            .limit(RECENT)
        ).all()
        events = connection.execute(
            select(AuditEvent.ts, AuditEvent.type, AuditEvent.data)
            .where(AuditEvent.actor == agent_id, AuditEvent.type.in_(OWN_EVENTS))
            .order_by(AuditEvent.seq.desc())
            .limit(RECENT)
        ).all()
        refused = connection.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.actor == agent_id,
                AuditEvent.type == "operation.refused",
                AuditEvent.ts >= since,
            )
        ).scalar_one()
        built = connection.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.actor == agent_id,
                AuditEvent.type == "brief.built",
                AuditEvent.ts >= since,
            )
        ).scalar_one()
    tasks = [Task(at, "approval", tool, status, reason) for at, status, reason, tool in approvals]
    tasks += [_event_task(ts, type_, raw) for ts, type_, raw in events]
    tasks.sort(key=lambda t: t.at, reverse=True)
    recent = tuple(tasks[:RECENT])
    if refused:
        counts["refused"] = refused
    if built:
        counts["built"] = built
    errors = sum(counts.get(s, 0) for s in FAILED) + refused
    return Activity(
        pending=pending,
        last_active=recent[0].at if recent else None,
        counts=counts,
        recent=recent,
        errors=errors,
    )
