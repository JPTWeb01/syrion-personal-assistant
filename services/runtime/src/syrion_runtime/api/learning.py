"""The Learning page's link to the Learning agent (ADR-0050, part 7j).

Like the Tasks page (ADR-0047): the WebSocket at /api/learning/ws carries requests to the
in-process Learning agent and never proposes or executes by itself. It needs a dashboard session
and an Origin header naming the runtime's own origin, so it works on this PC only.

Protocol, one JSON object per text frame:
  client  {"type": "read"}                  propose counting each study plan's steps
          {"type": "tick", "path", "index"} propose ticking one loaded step
          {"type": "quiz", "path"}          propose reading one note to be quizzed on
          {"type": "cancel"}                the card waiting, if any
  server  the same frames as /api/notes/ws: approval_needed, result, ended, refused, error, and
          {"type": "study", "study": {...}}  the plans as they are after a tick ran
          {"type": "quizzing"}               the local model is writing the questions
          {"type": "quiz", "quiz": {...}}    the questions, or why there are none
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.api.notes import CancelFrame, CardConnection
from syrion_runtime.gateway import PendingApproval
from syrion_runtime.learning_agent import PATH_CHARS, LearningAgent
from syrion_runtime.tools.notes import EDIT_TOOL, READ_TOOL
from syrion_runtime.tools.study_progress import MAX_STEPS

router = APIRouter(prefix="/api/learning", responses=ERRORS)


class StudyStep(BaseModel):
    index: int  # its place among the note's steps, from 0
    topic: str  # the heading above it, or ""
    text: str
    done: bool


class StudyNoteProgress(BaseModel):
    note: str  # relative to the vault
    name: str
    done: int
    total: int
    steps: list[StudyStep]
    more: bool  # more steps than were read


class StudyList(BaseModel):
    today: str  # YYYY-MM-DD on this PC
    loaded_at: int
    notes: list[StudyNoteProgress]
    more: bool  # more study notes than were read


class QuizQuestionOut(BaseModel):
    question: str
    answer: str


class QuizOut(BaseModel):
    note: str
    questions: list[QuizQuestionOut]
    fallback: str | None  # why there are no questions, or None


class LearningStatusResponse(BaseModel):
    vault: bool  # the vault is set and its source is on
    last: StudyList | None  # today's last load, kept in memory
    quiz: QuizOut | None  # the last quiz, kept in memory until the runtime restarts


@router.get("", operation_id="getLearningStatus", response_model=LearningStatusResponse)
def learning_status(request: Request, _: CurrentSession) -> LearningStatusResponse:
    # Only what the agent has kept; the vault isn't read without an approval.
    agent: LearningAgent = request.app.state.learning_agent
    last = agent.shown()
    return LearningStatusResponse(
        vault=request.app.state.vault_reader.vault() is not None,
        last=StudyList.model_validate(last) if last is not None else None,
        quiz=QuizOut.model_validate(made.public()) if (made := agent.last_quiz()) else None,
    )


class ReadFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["read"]


class TickFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # never the text to write: the agent builds it

    type: Literal["tick"]
    path: str = Field(min_length=1, max_length=PATH_CHARS)
    index: int = Field(ge=0, lt=MAX_STEPS)


class QuizFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["quiz"]
    path: str = Field(min_length=1, max_length=PATH_CHARS)


class _Frame(BaseModel):
    frame: Annotated[ReadFrame | TickFrame | QuizFrame | CancelFrame, Field(discriminator="type")]


class LearningConnection(CardConnection):
    CLOSED_REASON = "learning page closed"
    MAX_FRAME_CHARS = 1024

    def __init__(
        self, websocket: ChatSocket, *, agent: LearningAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._learning = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(self, frame: ReadFrame | TickFrame | QuizFrame) -> PendingApproval:
        if isinstance(frame, ReadFrame):
            return self._learning.propose_read()
        if isinstance(frame, TickFrame):
            return self._learning.propose_tick(frame.path, frame.index)
        return self._learning.propose_quiz(frame.path)

    def _shown(self, card: PendingApproval, result: dict[str, Any]) -> dict[str, Any]:
        if card.operation.tool == READ_TOOL:
            # The note's text goes to the local model only; the page gets the questions.
            return {"path": result.get("path")}
        return result

    async def _after(self, card: PendingApproval, result: dict[str, Any]) -> None:
        if card.operation.tool == READ_TOOL:
            await self._send({"type": "quizzing"})
            made = await asyncio.to_thread(self._learning.make_quiz, result)
            await self._send(
                {"type": "quiz", "quiz": QuizOut.model_validate(made.public()).model_dump()}
            )
            return
        if card.operation.tool != EDIT_TOOL:
            return
        shown = self._learning.shown()
        if shown is not None:
            await self._send(
                {"type": "study", "study": StudyList.model_validate(shown).model_dump(mode="json")}
            )


@router.websocket("/ws")
async def learning_socket(websocket: WebSocket) -> None:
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
    await LearningConnection(
        websocket, agent=app.state.learning_agent, auth=auth, token=token
    ).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
