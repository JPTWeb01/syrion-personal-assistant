"""The Jobs page's link to the jobs agent (ADR-0031), and Job Finder's status.

Like the Notes page (ADR-0029): the WebSocket at /api/jobs/ws carries requests to the in-process
jobs agent and never proposes or executes by itself. It needs a dashboard session and an Origin
header naming the runtime's own origin. The read's result goes to this page and nowhere else.

Protocol, one JSON object per text frame:
  client  {"type": "read"}      propose reading Job Finder's latest matches
          {"type": "run"}       propose starting a fresh Job Finder run on GitHub (ADR-0045);
                                approved only on this PC
          {"type": "cancel"}    the card waiting, if any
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
from syrion_runtime.jobs_agent import JobsAgent
from syrion_runtime.sources import Sources
from syrion_runtime.tools.job_finder import SOURCE, JobFinderStore
from syrion_runtime.tools.job_finder_run import JobFinderRun

router = APIRouter(prefix="/api/jobs", responses=ERRORS)


class JobsStatusResponse(BaseModel):
    repo: str | None  # the clone set with `syrion jobs set`, or None
    enabled: bool  # the Job Finder source switch
    github_key: bool  # a GitHub token is in Credential Manager (never the token itself)


@router.get("", operation_id="getJobsStatus", response_model=JobsStatusResponse)
def jobs_status(request: Request, _: CurrentSession) -> JobsStatusResponse:
    # Only what the runtime has recorded; git isn't run without an approval.
    store: JobFinderStore = request.app.state.jobfinder
    sources: Sources = request.app.state.sources
    run: JobFinderRun = request.app.state.jobfinder_run
    return JobsStatusResponse(
        repo=store.get(), enabled=sources.enabled(SOURCE), github_key=run.key_set()
    )


class ReadFrame(BaseModel):
    type: Literal["read"]


class RunFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # the page can't name a repository or workflow

    type: Literal["run"]


class _Frame(BaseModel):
    frame: Annotated[ReadFrame | RunFrame | CancelFrame, Field(discriminator="type")]


class JobsConnection(CardConnection):
    CLOSED_REASON = "jobs page closed"
    MAX_FRAME_CHARS = 256

    def __init__(
        self, websocket: ChatSocket, *, agent: JobsAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._jobs = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(self, frame: ReadFrame | RunFrame) -> PendingApproval:
        if isinstance(frame, RunFrame):
            return self._jobs.propose_run()
        return self._jobs.propose_read()


@router.websocket("/ws")
async def jobs_socket(websocket: WebSocket) -> None:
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
    await JobsConnection(websocket, agent=app.state.jobs_agent, auth=auth, token=token).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
