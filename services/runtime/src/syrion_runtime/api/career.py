"""The Applications page's link to the career agent (ADR-0041, part 8b-1), and its status.

Like the Jobs page (ADR-0031): the WebSocket at /api/career/ws carries requests to the in-process
career agent and never proposes or executes by itself. It needs a dashboard session and an Origin
header naming the runtime's own origin, so it works on this PC only; the phone has no route to it.

Protocol, one JSON object per text frame:
  client  {"type": "read"}                         propose reading the application notes
          {"type": "log", "company", "role", ...}  propose a new application note
          {"type": "status", "path", "status"}     propose a status change on a loaded note
          {"type": "cancel"}                       the card waiting, if any
  server  the same frames as /api/notes/ws: approval_needed, result, ended, refused, error
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Request, WebSocket
from pydantic import BaseModel, Field

from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.api.notes import CancelFrame, CardConnection
from syrion_runtime.career_agent import CareerAgent
from syrion_runtime.gateway import PendingApproval
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.tools.career import FOLDER, FOLLOW_UP_DAYS, LINK_CHARS, STATUSES

router = APIRouter(prefix="/api/career", responses=ERRORS)

Status = Literal["applied", "interview", "offer", "rejected", "withdrawn"]
ShownStatus = Literal["applied", "interview", "offer", "rejected", "withdrawn", "other"]


class ApplicationResponse(BaseModel):
    path: str
    company: str
    role: str
    status: ShownStatus
    applied: str | None
    updated: str | None
    link: str | None
    job_id: str
    follow_up: bool


class CareerStatusResponse(BaseModel):
    vault: bool  # a vault is set with `syrion vault set`
    enabled: bool  # the vault source switch
    folder: str  # the applications folder, relative to the vault
    folder_ready: bool  # the folder is there (Syrion never makes it)
    statuses: list[Status]
    follow_up_days: int
    applications: list[ApplicationResponse] | None  # the last load, or None before one
    more: bool


@router.get("", operation_id="getCareerStatus", response_model=CareerStatusResponse)
def career_status(request: Request, _: CurrentSession) -> CareerStatusResponse:
    # Whether the folder is there, and the last approved load; no note is read here.
    agent: CareerAgent = request.app.state.career_agent
    reader: VaultReader = request.app.state.vault_reader
    vault = request.app.state.vaults.get()
    enabled = reader.vault() is not None
    ready = False
    if vault is not None and enabled:
        path = reader.absolute(vault, FOLDER)
        ready = path is not None and os.path.isdir(path)
    kept = agent.kept()
    shown = agent.shown()
    return CareerStatusResponse(
        vault=vault is not None,
        enabled=enabled,
        folder=FOLDER,
        folder_ready=ready,
        statuses=list(STATUSES),
        follow_up_days=FOLLOW_UP_DAYS,
        applications=None
        if shown is None
        else [ApplicationResponse.model_validate(a) for a in shown],
        more=bool(kept and kept.more),
    )


class ReadFrame(BaseModel):
    type: Literal["read"]


class LogFrame(BaseModel):
    """I applied: from a Job Finder match (with job_id) or the page's form."""

    type: Literal["log"]
    company: str = Field(max_length=500)
    role: str = Field(max_length=500)
    applied: str | None = Field(default=None, max_length=10)  # YYYY-MM-DD; today when left out
    link: str | None = Field(default=None, max_length=LINK_CHARS)
    location: str = Field(default="", max_length=500)
    score: int | None = None
    job_id: str = Field(default="", max_length=200)


class StatusFrame(BaseModel):
    type: Literal["status"]
    path: str = Field(max_length=512)
    status: Status


class _Frame(BaseModel):
    frame: Annotated[ReadFrame | LogFrame | StatusFrame | CancelFrame, Field(discriminator="type")]


class CareerConnection(CardConnection):
    CLOSED_REASON = "applications page closed"
    MAX_FRAME_CHARS = 8192

    def __init__(
        self, websocket: ChatSocket, *, agent: CareerAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._career = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(self, frame: ReadFrame | LogFrame | StatusFrame) -> PendingApproval:
        if isinstance(frame, ReadFrame):
            return self._career.propose_read()
        if isinstance(frame, LogFrame):
            return self._career.propose_applied(
                company=frame.company,
                role=frame.role,
                applied=frame.applied,
                link=frame.link,
                location=frame.location,
                score=frame.score,
                job_id=frame.job_id,
            )
        return self._career.propose_status(frame.path, frame.status)


@router.websocket("/ws")
async def career_socket(websocket: WebSocket) -> None:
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
    await CareerConnection(websocket, agent=app.state.career_agent, auth=auth, token=token).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
