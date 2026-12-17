"""The Research page's link to the Research agent (ADR-0048, part 7h).

Like the Tasks page (ADR-0047): the WebSocket at /api/research/ws carries requests to the
in-process Research agent and never proposes or executes by itself. It needs a dashboard session
and an Origin header naming the runtime's own origin, so it works on this PC only; the relay has
no message for it.

Protocol, one JSON object per text frame:
  client  {"type": "ask", "question"}          answer from your own data; no card
          {"type": "cloud", "model", "public"}  propose sending the last question to that model
          {"type": "save"}                      propose saving the last answer as a note
          {"type": "cancel"}                    the card waiting, if any
  server  {"type": "answer", "research": {...}} what the question found and the local answer
          and the same frames as /api/notes/ws: approval_needed, result, ended, refused, error
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.api.notes import REFUSALS, CancelFrame, CardConnection
from syrion_runtime.gateway import PendingApproval
from syrion_runtime.research import QUESTION_CHARS
from syrion_runtime.research_agent import ResearchAgent

router = APIRouter(prefix="/api/research", responses=ERRORS)


class ResearchSource(BaseModel):
    n: int  # the [n] the answer cites
    source: str  # vault, chats, jobs or code
    path: str  # the note's path, the conversation's id, or a Job Finder match
    heading: str
    excerpt: str  # the start of the passage


class ResearchCloud(BaseModel):
    model: str
    text: str  # empty when the request ended without a reply
    code: str | None  # why it ended without one


class ResearchAnswer(BaseModel):
    question: str
    asked_at: int
    answer: str  # the local model's answer; empty when it wasn't used
    sources: list[ResearchSource]
    note: str | None  # "none" when nothing was found
    fallback: str | None  # why the local model wasn't used
    cloud: ResearchCloud | None


class ResearchStatusResponse(BaseModel):
    vault: bool  # the vault is set and its source is on
    search: bool  # at least one Chat search source is on for this PC
    last: ResearchAnswer | None  # the last answer, kept in memory


@router.get("", operation_id="getResearchStatus", response_model=ResearchStatusResponse)
def research_status(request: Request, _: CurrentSession) -> ResearchStatusResponse:
    agent: ResearchAgent = request.app.state.research_agent
    last = agent.kept()
    return ResearchStatusResponse(
        vault=request.app.state.vault_reader.vault() is not None,
        search=bool(request.app.state.search.permission.searchable(remote=False)),
        last=ResearchAnswer.model_validate(last) if last is not None else None,
    )


class AskFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["ask"]
    question: str = Field(min_length=1, max_length=QUESTION_CHARS)


class CloudFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # never the text: the agent sends the last question

    type: Literal["cloud"]
    model: str = Field(min_length=1, max_length=100)
    public: bool = False


class SaveFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # never the text: the agent writes the note

    type: Literal["save"]


class _Frame(BaseModel):
    frame: Annotated[AskFrame | CloudFrame | SaveFrame | CancelFrame, Field(discriminator="type")]


class ResearchConnection(CardConnection):
    CLOSED_REASON = "research page closed"
    MAX_FRAME_CHARS = 2048

    def __init__(
        self, websocket: ChatSocket, *, agent: ResearchAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._research = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    async def _handled(self, frame: Any) -> bool:
        if not isinstance(frame, AskFrame):
            return False
        try:
            found = await asyncio.to_thread(self._research.ask, frame.question)
        except REFUSALS as error:
            await self._refused(error)
            return True
        shown = ResearchAnswer.model_validate(found).model_dump(mode="json")
        await self._send({"type": "answer", "research": shown})
        return True

    def _propose(self, frame: CloudFrame | SaveFrame) -> PendingApproval:
        if isinstance(frame, CloudFrame):
            return self._research.propose_cloud(frame.model, frame.public)
        return self._research.propose_save()


@router.websocket("/ws")
async def research_socket(websocket: WebSocket) -> None:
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
    await ResearchConnection(
        websocket, agent=app.state.research_agent, auth=auth, token=token
    ).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
