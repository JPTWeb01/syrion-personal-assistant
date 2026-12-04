"""The Applications page's link to the career agent (ADR-0041, part 8b-1), and its status.

Like the Jobs page (ADR-0031): the WebSocket at /api/career/ws carries requests to the in-process
career agent and never proposes or executes by itself. It needs a dashboard session and an Origin
header naming the runtime's own origin, so it works on this PC only; the phone has no route to it.

Protocol, one JSON object per text frame:
  client  {"type": "read"}                         propose reading the application notes
          {"type": "log", "company", "role", ...}  propose a new application note
          {"type": "status", "path", "status"}     propose a status change on a loaded note
          {"type": "plan"}                         propose reading this week's gaps (ADR-0042)
          {"type": "save_plan"}                    propose saving that plan as a new note
          {"type": "prep", "path"}                 propose reading an interview's prep (ADR-0043)
          {"type": "stack_prep", "path", "stack"}  the same for one logged by hand (ADR-0044)
          {"type": "save_prep"}                    propose saving that prep as a new note
          {"type": "cancel"}                       the card waiting, if any
  server  the same frames as /api/notes/ws: approval_needed, result, ended, refused, error, and
          {"type": "planning"}                     the local model is writing the plan
          {"type": "plan", "plan": {...}}          the plan, kept for the rest of the week
          {"type": "prep", "prep": {...}}          the interview prep page, kept until another
"""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request, WebSocket
from pydantic import BaseModel, Field

from syrion_runtime.api.auth import COOKIE, ERRORS, CurrentSession
from syrion_runtime.api.chat import ChatSocket, SessionCheck
from syrion_runtime.api.notes import REFUSALS, CancelFrame, CardConnection
from syrion_runtime.career_agent import CareerAgent
from syrion_runtime.gateway import PendingApproval
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.study_plan import STUDY_FOLDER, STUDY_MODEL, StudyPlan
from syrion_runtime.tools.career import FOLDER, FOLLOW_UP_DAYS, LINK_CHARS, STATUSES
from syrion_runtime.tools.interview_prep import PREP_FOLDER, STACK_TOOL, TECH_CHARS, Prep
from syrion_runtime.tools.interview_prep import TOOL as PREP_TOOL
from syrion_runtime.tools.job_finder import SOURCE as JOBS_SOURCE
from syrion_runtime.tools.job_finder import JobFinderStore
from syrion_runtime.tools.study_gaps import TOOL as GAPS_TOOL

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


class StudyTopicResponse(BaseModel):
    name: str
    matches: int  # how many of the matches read asked for it
    why: str
    steps: list[str]


class StudyPlanResponse(BaseModel):
    day: str
    week: str
    since: str
    considered: int
    recent: int
    topics: list[StudyTopicResponse]
    guides: list[str]
    left_out: int
    by: Literal["model", "list", "empty"]
    fallback: str | None
    model: str  # the local model that writes plans


def plan_response(study: StudyPlan) -> StudyPlanResponse:
    return StudyPlanResponse(
        day=study.day.isoformat(),
        week=study.week,
        since=study.since,
        considered=study.considered,
        recent=study.recent,
        topics=[
            StudyTopicResponse(name=t.name, matches=t.matches, why=t.why, steps=list(t.steps))
            for t in study.topics
        ],
        guides=list(study.guides),
        left_out=study.left_out,
        by=study.by,
        fallback=study.fallback,
        model=STUDY_MODEL,
    )


class PrepFactResponse(BaseModel):
    fact: str
    source: str | None


class PrepQuestionResponse(BaseModel):
    type: str
    question: str
    talking_points: list[str]


class PrepJobResponse(BaseModel):
    id: str
    title: str
    company: str
    location: str
    url: str | None
    score: int
    company_summary: str
    facts: list[PrepFactResponse]
    tech_stack: list[str]
    why: list[str]
    gaps: list[str]
    questions: list[PrepQuestionResponse]
    ask_them: list[str]


class PrepProjectResponse(BaseModel):
    note: str
    name: str
    status: str | None
    next: str | None
    techs: list[str]  # the techs in the job's stack that the note mentions


class PrepGuideResponse(BaseModel):
    project: str
    sections: list[str]  # titles of the sections that mention the job's stack


class PrepResponse(BaseModel):
    path: str  # the application note it is for
    company: str
    role: str
    day: str
    committed: str | None  # when Job Finder's matches were last downloaded
    job: PrepJobResponse | None  # None for an interview logged by hand (ADR-0044)
    stack: list[str]  # the techs typed for one logged by hand; empty otherwise
    # For one logged by hand: "ok", or why the study guides were left out
    # ("not_set", "off", "unavailable"). Always "ok" for one from Job Finder.
    guides_state: Literal["ok", "not_set", "off", "unavailable"]
    vault: bool  # the vault was on, so project notes could be matched
    projects: list[PrepProjectResponse]
    guides: list[PrepGuideResponse]
    study: list[str]  # this week's study plan topics that touch the stack


def prep_response(prep: Prep) -> PrepResponse:
    read = prep.read
    return PrepResponse(
        path=prep.path,
        company=prep.company,
        role=prep.role,
        day=prep.day.isoformat(),
        committed=read.get("committed") or None,
        job=PrepJobResponse.model_validate(read["job"]) if "job" in read else None,
        stack=list(read.get("stack", [])),
        guides_state=read.get("guides_state", "ok"),
        vault=bool(read.get("vault")),
        projects=[PrepProjectResponse.model_validate(p) for p in read.get("projects", [])],
        guides=[PrepGuideResponse.model_validate(g) for g in read.get("guides", [])],
        study=list(prep.study),
    )


class CareerStatusResponse(BaseModel):
    vault: bool  # a vault is set with `syrion vault set`
    enabled: bool  # the vault source switch
    folder: str  # the applications folder, relative to the vault
    folder_ready: bool  # the folder is there (Syrion never makes it)
    statuses: list[Status]
    follow_up_days: int
    applications: list[ApplicationResponse] | None  # the last load, or None before one
    more: bool
    jobs: bool = False  # Job Finder is set and its source is on, for the study plan
    study_folder: str = STUDY_FOLDER
    study_folder_ready: bool = False
    plan: StudyPlanResponse | None = None  # this week's study plan (ADR-0042)
    prep_folder: str = PREP_FOLDER
    prep_folder_ready: bool = False
    prep: PrepResponse | None = None  # the last interview prep page (ADR-0043)


@router.get("", operation_id="getCareerStatus", response_model=CareerStatusResponse)
def career_status(request: Request, _: CurrentSession) -> CareerStatusResponse:
    # Whether the folder is there, and the last approved load; no note is read here.
    agent: CareerAgent = request.app.state.career_agent
    reader: VaultReader = request.app.state.vault_reader
    vault = request.app.state.vaults.get()
    enabled = reader.vault() is not None
    ready = study_ready = prep_ready = False
    if vault is not None and enabled:
        path = reader.absolute(vault, FOLDER)
        ready = path is not None and os.path.isdir(path)
        study = reader.absolute(vault, STUDY_FOLDER)
        study_ready = study is not None and os.path.isdir(study)
        interviews = reader.absolute(vault, PREP_FOLDER)
        prep_ready = interviews is not None and os.path.isdir(interviews)
    jobfinder: JobFinderStore = request.app.state.jobfinder
    sources: Sources = request.app.state.sources
    kept = agent.kept()
    shown = agent.shown()
    last = agent.last_plan()
    prep = agent.last_prep()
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
        jobs=jobfinder.get() is not None and sources.enabled(JOBS_SOURCE),
        study_folder_ready=study_ready,
        plan=plan_response(last) if last is not None else None,
        prep_folder_ready=prep_ready,
        prep=prep_response(prep) if prep is not None else None,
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


class PlanFrame(BaseModel):
    type: Literal["plan"]


class SavePlanFrame(BaseModel):
    type: Literal["save_plan"]


class PrepFrame(BaseModel):
    type: Literal["prep"]
    path: str = Field(max_length=512)


class StackPrepFrame(BaseModel):
    type: Literal["stack_prep"]
    path: str = Field(max_length=512)
    stack: list[Annotated[str, Field(max_length=TECH_CHARS)]] = Field(max_length=30)


class SavePrepFrame(BaseModel):
    type: Literal["save_prep"]


_Proposal = (
    ReadFrame
    | LogFrame
    | StatusFrame
    | PlanFrame
    | SavePlanFrame
    | PrepFrame
    | StackPrepFrame
    | SavePrepFrame
)


class _Frame(BaseModel):
    frame: Annotated[
        _Proposal | CancelFrame,
        Field(discriminator="type"),
    ]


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

    def _propose(self, frame: _Proposal) -> PendingApproval:
        if isinstance(frame, PrepFrame):
            return self._career.propose_prep(frame.path)
        if isinstance(frame, StackPrepFrame):
            return self._career.propose_stack_prep(frame.path, frame.stack)
        if isinstance(frame, SavePrepFrame):
            return self._career.propose_prep_note()
        if isinstance(frame, ReadFrame):
            return self._career.propose_read()
        if isinstance(frame, PlanFrame):
            return self._career.propose_plan()
        if isinstance(frame, SavePlanFrame):
            return self._career.propose_plan_note()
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

    def _shown(self, card: PendingApproval, result: dict[str, Any]) -> dict[str, Any]:
        if card.operation.tool == GAPS_TOOL:
            # The gaps went to the local model; the plan follows in the plan frame.
            return {
                "since": result.get("since"),
                "matches": len(result.get("matches", [])),
                "recent": result.get("recent", 0),
            }
        if card.operation.tool == PREP_TOOL:
            # The page follows in the prep frame.
            return {"job_id": result.get("job", {}).get("id")}
        if card.operation.tool == STACK_TOOL:
            return {"stack": result.get("stack", [])}
        return result

    async def _after(self, card: PendingApproval, result: dict[str, Any]) -> None:
        if card.operation.tool in (PREP_TOOL, STACK_TOOL):
            prep = self._career.last_prep()
            if prep is not None:
                await self._send(
                    {"type": "prep", "prep": prep_response(prep).model_dump(mode="json")}
                )
            return
        if card.operation.tool != GAPS_TOOL:
            return
        await self._send({"type": "planning"})
        try:
            study = await asyncio.to_thread(self._career.make_plan, result)
        except REFUSALS as error:
            await self._refused(error)
            return
        await self._send({"type": "plan", "plan": plan_response(study).model_dump(mode="json")})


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
