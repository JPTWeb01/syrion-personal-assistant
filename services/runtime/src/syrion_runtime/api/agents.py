"""The Agent center (ADR-0036): every registered agent, its allowlist and what it has done.

Read-only, behind a dashboard session. Only ids, tool names, statuses, times and reason codes
are returned, never what an operation read or sent. The relay doesn't carry it: on a phone the
Agent center says it's on the PC.
"""

from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, FastAPI, Request
from pydantic import BaseModel

from syrion_runtime.agents.activity import activity
from syrion_runtime.agents.registry import AgentRegistry
from syrion_runtime.api.auth import ERRORS, CurrentSession


class TaskResponse(BaseModel):
    at: int
    kind: Literal["approval", "refused", "brief"]
    tool: str | None
    status: str
    reason: str | None


class AgentResponse(BaseModel):
    id: str
    name: str
    description: str
    tools: list[str]
    reads: list[str]
    status: Literal["idle", "waiting"]
    pending: int
    last_active: int | None
    counts: dict[str, int]
    errors: int
    recent: list[TaskResponse]


class AgentsResponse(BaseModel):
    agents: list[AgentResponse]


router = APIRouter(prefix="/api/agents", responses=ERRORS)


@router.get("", operation_id="listAgents", response_model=AgentsResponse)
def list_agents(request: Request, _: CurrentSession) -> AgentsResponse:
    registry: AgentRegistry = request.app.state.agents
    now = int(time.time())
    out: list[AgentResponse] = []
    for agent in registry.all():
        done = activity(request.app.state.engine, agent.id, now)
        out.append(
            AgentResponse(
                id=agent.id,
                name=agent.name,
                description=agent.description,
                tools=sorted(agent.tools),
                reads=list(agent.reads),
                status="waiting" if done.pending else "idle",
                pending=done.pending,
                last_active=done.last_active,
                counts=done.counts,
                errors=done.errors,
                recent=[
                    TaskResponse(
                        at=t.at, kind=t.kind, tool=t.tool, status=t.status, reason=t.reason
                    )
                    for t in done.recent
                ],
            )
        )
    return AgentsResponse(agents=out)


def install(app: FastAPI) -> None:
    app.include_router(router)
