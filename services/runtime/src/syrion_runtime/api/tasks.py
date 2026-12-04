"""The Tasks page's link to the Productivity agent (ADR-0047, part 7g).

Like the Applications page (ADR-0041): the WebSocket at /api/tasks/ws carries requests to the
in-process Productivity agent and never proposes or executes by itself. It needs a dashboard
session and an Origin header naming the runtime's own origin, so it works on this PC only.

Protocol, one JSON object per text frame:
  client  {"type": "read"}                  propose gathering each project's Next list
          {"type": "done", "path", "index"} propose moving one loaded item to the Done list
          {"type": "cancel"}                the card waiting, if any
  server  the same frames as /api/notes/ws: approval_needed, result, ended, refused, error, and
          {"type": "tasks", "tasks": {...}}  the list as it is after a Done card ran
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
from syrion_runtime.productivity_agent import ProductivityAgent
from syrion_runtime.tools.notes import EDIT_TOOL
from syrion_runtime.tools.tasks import MAX_TASKS

router = APIRouter(prefix="/api/tasks", responses=ERRORS)


class TaskItem(BaseModel):
    index: int  # its place in the note's open Next items, from 0
    text: str
    due: str | None  # YYYY-MM-DD, the first date in the item, or None


class TaskNote(BaseModel):
    note: str  # relative to the vault
    name: str
    status: str | None
    next_heading: bool  # the note has a Next heading at all
    tasks: list[TaskItem]
    more: bool  # more open items than were read


class TasksList(BaseModel):
    today: str  # YYYY-MM-DD on this PC
    loaded_at: int
    notes: list[TaskNote]
    more: bool  # more open project notes than were read


class TasksStatusResponse(BaseModel):
    vault: bool  # the vault is set and its source is on
    last: TasksList | None  # today's last load, kept in memory


@router.get("", operation_id="getTasksStatus", response_model=TasksStatusResponse)
def tasks_status(request: Request, _: CurrentSession) -> TasksStatusResponse:
    # Only what the agent has kept; the vault isn't read without an approval.
    agent: ProductivityAgent = request.app.state.productivity_agent
    last = agent.shown()
    return TasksStatusResponse(
        vault=request.app.state.vault_reader.vault() is not None,
        last=TasksList.model_validate(last) if last is not None else None,
    )


class ReadFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["read"]


class DoneFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # never the text to write: the agent builds it

    type: Literal["done"]
    path: str = Field(min_length=1, max_length=400)
    index: int = Field(ge=0, lt=MAX_TASKS)


class _Frame(BaseModel):
    frame: Annotated[ReadFrame | DoneFrame | CancelFrame, Field(discriminator="type")]


class TasksConnection(CardConnection):
    CLOSED_REASON = "tasks page closed"
    MAX_FRAME_CHARS = 1024

    def __init__(
        self, websocket: ChatSocket, *, agent: ProductivityAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._tasks = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(self, frame: ReadFrame | DoneFrame) -> PendingApproval:
        if isinstance(frame, ReadFrame):
            return self._tasks.propose_read()
        return self._tasks.propose_done(frame.path, frame.index)

    async def _after(self, card: PendingApproval, result: dict[str, Any]) -> None:
        if card.operation.tool != EDIT_TOOL:
            return
        shown = self._tasks.shown()
        if shown is not None:
            await self._send(
                {"type": "tasks", "tasks": TasksList.model_validate(shown).model_dump(mode="json")}
            )


@router.websocket("/ws")
async def tasks_socket(websocket: WebSocket) -> None:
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
    await TasksConnection(
        websocket, agent=app.state.productivity_agent, auth=auth, token=token
    ).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
