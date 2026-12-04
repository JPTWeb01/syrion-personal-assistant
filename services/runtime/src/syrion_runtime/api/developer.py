"""The Developer page's link to the Developer agent (ADR-0046, part 7f).

Like the Jobs page (ADR-0031): the WebSocket at /api/developer/ws carries requests to the
in-process Developer agent and never proposes or executes by itself. It needs a dashboard session
and an Origin header naming the runtime's own origin. The check's result goes to this page and
nowhere else; the agent keeps it for the rest of the day, and the brief shows only names and
counts from it.

Protocol, one JSON object per text frame:
  client  {"type": "check"}     propose checking the repositories; approved only on this PC
          {"type": "cancel"}    the card waiting, if any
  server  the same frames as /api/notes/ws: approval_needed, result, ended, refused, error
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.api.notes import CancelFrame, CardConnection
from syrion_runtime.developer_agent import DeveloperAgent
from syrion_runtime.gateway import PendingApproval
from syrion_runtime.sources import Sources
from syrion_runtime.tools.project_repo import SOURCE, ProjectsStore

router = APIRouter(prefix="/api/developer", responses=ERRORS)


class RepoStatusItem(BaseModel):
    note: str  # relative to the vault
    name: str
    repo: str  # the note's repo: line
    code: str | None = None  # why it wasn't checked (repo_not_found, git_failed...), or None
    attention: bool = False
    branch: str | None = None
    default_branch: str | None = None
    detached: bool = False
    other_branch: bool = False
    upstream: bool = False
    ahead: int | None = None  # None without an upstream
    behind: int | None = None
    changed: int = 0
    conflicts: int = 0
    untracked: int = 0
    stashes: int = 0
    worktrees: int = 0  # besides the main one
    last_commit: str | None = None  # YYYY-MM-DD, or None with no commits


class RepoCheckResponse(BaseModel):
    checked_at: int
    repos: list[RepoStatusItem]
    without_repo: int  # open project notes with no repo: line
    more: bool  # more notes with a repo: line than were read


class DeveloperStatusResponse(BaseModel):
    projects: str | None  # the folder set with `syrion projects set`, or None
    enabled: bool  # the Code projects source switch
    vault: bool  # the vault is set and its source is on
    last: RepoCheckResponse | None  # today's last check, kept in memory


def check_response(result: dict[str, Any]) -> RepoCheckResponse:
    return RepoCheckResponse.model_validate(result)


@router.get("", operation_id="getDeveloperStatus", response_model=DeveloperStatusResponse)
def developer_status(request: Request, _: CurrentSession) -> DeveloperStatusResponse:
    # Only what the runtime has recorded and kept; git isn't run without an approval.
    store: ProjectsStore = request.app.state.projects
    sources: Sources = request.app.state.sources
    agent: DeveloperAgent = request.app.state.developer_agent
    last = agent.last_check()
    return DeveloperStatusResponse(
        projects=store.get(),
        enabled=sources.enabled(SOURCE),
        vault=request.app.state.vault_reader.vault() is not None,
        last=check_response(last) if last is not None else None,
    )


class CheckFrame(BaseModel):
    model_config = ConfigDict(extra="forbid")  # the page can't name a folder or a command

    type: Literal["check"]


class _Frame(BaseModel):
    frame: Annotated[CheckFrame | CancelFrame, Field(discriminator="type")]


class DeveloperConnection(CardConnection):
    CLOSED_REASON = "developer page closed"
    MAX_FRAME_CHARS = 256

    def __init__(
        self, websocket: ChatSocket, *, agent: DeveloperAgent, auth: SessionCheck, token: str
    ) -> None:
        super().__init__(websocket, agent=agent, auth=auth, token=token)
        self._developer = agent

    def _parse(self, value: object) -> BaseModel:
        return _Frame.model_validate({"frame": value}).frame

    def _propose(self, frame: CheckFrame) -> PendingApproval:
        return self._developer.propose_status()

    async def _after(self, card: PendingApproval, result: dict[str, Any]) -> None:
        self._developer.remember(result)


@router.websocket("/ws")
async def developer_socket(websocket: WebSocket) -> None:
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
    await DeveloperConnection(
        websocket, agent=app.state.developer_agent, auth=auth, token=token
    ).run()


def install(app: FastAPI) -> None:
    app.include_router(router)
