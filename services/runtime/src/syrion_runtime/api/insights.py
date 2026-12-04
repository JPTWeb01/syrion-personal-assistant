"""The Insights page's link to the Business Intelligence agent (ADR-0049, part 7i).

GET /api/insights counts the last 7 days from Syrion's own records, read-only, for a dashboard
session. The WebSocket at /api/insights/ws carries the one proposal, saving the numbers as a note;
like the Tasks page (ADR-0047) it never proposes or executes by itself, needs a session and the
runtime's own Origin, and the relay has no message for it.

Protocol, one JSON object per text frame:
  client  {"type": "save"}     propose saving this week's numbers as a note
          {"type": "cancel"}   the card waiting, if any
  server  the same frames as /api/notes/ws: approval_needed, result, ended, refused, error
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.api.notes import CancelFrame, CardConnection
from syrion_runtime.gateway import PendingApproval
from syrion_runtime.insights_agent import InsightsAgent

router = APIRouter(prefix="/api/insights", responses=ERRORS)


class SiteInsight(BaseModel):
    url: str
    enabled: bool
    checks: int  # the kept checks counted (the last 24)
    up: int  # of those, the ones that weren't down
    avg_ms: int | None
    state: str | None  # the latest check's state
    cert_days: int | None


class ModelInsight(BaseModel):
    provider: str
    model: str
    cloud: bool
    requests: int
    errors: int
    tokens: int
    charged_micro_usd: int


class AgentInsight(BaseModel):
    agent: str
    proposed: int
    executed: int
    denied: int
    failed: int


class ProjectInsight(BaseModel):
    name: str
    commits: int
    more: bool
    read: bool  # False: the repository wasn't read


class InsightsReport(BaseModel):
    week: str
    since: int  # Unix seconds: the start of the 7 days counted
    sites: list[SiteInsight]
    models: list[ModelInsight]
    agents: list[AgentInsight]
    tasks_done: int
    applications: dict[str, int] | None  # by status; None until the Applications page loaded
    follow_ups: int
    projects: list[ProjectInsight] | None  # None until this week's review was made


class InsightsStatusResponse(BaseModel):
    vault: bool  # the vault is set and its source is on, so the numbers can be saved
    insights: InsightsReport


@router.get("", operation_id="getInsights", response_model=InsightsStatusResponse)
def insights_status(request: Request, _: CurrentSession) -> InsightsStatusResponse:
    agent: InsightsAgent = request.app.state.insights_agent
    return InsightsStatusResponse(
        vault=request.app.state.vault_reader.vault() is not None,
        insights=InsightsReport.model_validate(agent.count().public()),
    )


class SaveFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # never the text: the agent writes the note

    type: Literal["save"]


class _Frame(BaseModel):
    frame: Annotated[SaveFrame | CancelFrame, Field(discriminator="type")]


class InsightsConnection(CardConnection):
    CLOSED_REASON = "insights page closed"
    MAX_FRAME_CHARS = 256

    def __init__(
        self, websocket: ChatSocket, *, agent: InsightsAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._insights = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(self, frame: SaveFrame) -> PendingApproval:
        return self._insights.propose_save()


@router.websocket("/ws")
async def insights_socket(websocket: WebSocket) -> None:
    app = websocket.app
    origin = websocket.headers.get("origin", "").lower().rstrip("/")
    if origin not in app.state.post_origins:
        await websocket.close(code=1008)
        return
    token = websocket.cookies.get(COOKIE) or ""
    auth = app.state.auth
    if await asyncio.to_thread(auth.authenticate, token) is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    await InsightsConnection(
        websocket, agent=app.state.insights_agent, auth=auth, token=token
    ).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
