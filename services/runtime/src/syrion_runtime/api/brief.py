"""The morning brief and its switches (ADR-0036).

``GET /api/brief`` returns today's brief, building it the first time it's asked for on a local
day; ``POST /api/brief/refresh`` builds it again. The switches work like Chat search's: every
route needs a dashboard session and every POST the same-origin checks; turning one off needs only
the session; turning one on needs a fresh passkey assertion from one of the PC's passkeys over a
challenge naming the switch and its current state, is refused during an emergency stop, and lasts
90 days.

The relay never forwards these routes. A paired phone asks for the brief with a sealed
``brief.get`` message instead, answered only while the ``phone`` switch is on.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.api.sources import EnableOptionsResponse, EnableRequest
from syrion_runtime.api.stop import Stops
from syrion_runtime.brief.service import BriefRefused, BriefService
from syrion_runtime.sources import SourceError

SwitchParam = Annotated[str, PathParam(pattern=r"^[a-z]{1,32}$")]
SectionState = Literal["ok", "off", "unavailable", "error"]
STATUS = {"stopped": 423, "phone_off": 403}


class BriefSwitchResponse(BaseModel):
    name: Literal[
        "jobs",
        "inbox",
        "projects",
        "deadlines",
        "websites",
        "review",
        "applications",
        "study",
        "repos",
        "mail",
        "phone",
    ]
    label: str
    description: str
    on: bool
    until: int | None
    expired: bool


class BriefSwitchesResponse(BaseModel):
    switches: list[BriefSwitchResponse]


class BriefMatch(BaseModel):
    id: str
    title: str
    company: str
    score: int
    url: str | None


class BriefJobs(BaseModel):
    state: SectionState
    code: str | None = None
    date: str | None = None  # the day Job Finder found the newest matches
    new: int = 0
    committed: str | None = None
    top: list[BriefMatch] = []


class BriefInbox(BaseModel):
    state: SectionState
    code: str | None = None
    count: int = 0
    more: bool = False
    notes: list[str] = []
    suggested: int = 0  # of those, how many have a folder suggested today (ADR-0038)


class BriefProject(BaseModel):
    note: str
    name: str
    status: str | None
    next: str | None


class BriefProjects(BaseModel):
    state: SectionState
    code: str | None = None
    items: list[BriefProject] = []
    more: bool = False


class BriefDeadline(BaseModel):
    date: str
    name: str  # amounts and long numbers already cut out
    days: int  # negative when overdue
    level: Literal["overdue", "soon", "ahead"]


class BriefDeadlines(BaseModel):
    state: SectionState
    code: str | None = None
    items: list[BriefDeadline] = []
    more: bool = False
    later: int = 0  # open lines due after the next 30 days


class BriefWebsite(BaseModel):
    host: str
    state: Literal["soon", "expiring", "down"]
    cert_days: int | None
    detail: str | None
    checked_at: int


class BriefWebsites(BaseModel):
    """The ticked sites' last checks (ADR-0039), read again on every open, not once a day."""

    state: SectionState
    code: str | None = None
    total: int = 0  # ticked sites
    up: int = 0  # of those, how many loaded at their last check
    unchecked: int = 0
    items: list[BriefWebsite] = []  # the ones that need a look, worst first


class BriefReviewItem(BaseModel):
    name: str
    commits: int  # in the last 7 days
    more: bool = False  # more commits than were read


class BriefReview(BaseModel):
    """Names and commit counts from this week's project review (ADR-0040), read on every open."""

    state: SectionState
    code: str | None = None
    week: str | None = None  # 2026-W49
    reviewed: bool = False  # whether the review has been run this week
    remind: bool = False  # a Monday without a review yet
    items: list[BriefReviewItem] = []


class BriefApplicationCounts(BaseModel):
    applied: int = 0
    interview: int = 0
    offer: int = 0
    rejected: int = 0
    withdrawn: int = 0
    other: int = 0  # a status the tracker doesn't know


class BriefApplications(BaseModel):
    """How the application notes stand (ADR-0041): counts only, read again on every open."""

    state: SectionState
    code: str | None = None
    total: int = 0
    statuses: BriefApplicationCounts = BriefApplicationCounts()
    follow_up: int = 0  # at "applied" for 14 days or more with no change
    more: bool = False  # more notes than were read


class BriefStudy(BaseModel):
    """This week's study plan (ADR-0042): topic names only, read again on every open."""

    state: SectionState
    code: str | None = None
    week: str | None = None
    planned: bool = False  # whether the plan has been made this week
    remind: bool = False  # a Monday without a plan yet
    topics: list[str] = []


class BriefRepo(BaseModel):
    name: str  # the project note's title; never a branch or file name
    changed: int = 0  # tracked files changed
    untracked: int = 0
    ahead: int = 0  # commits not pushed, as of the last fetch
    unpushed: bool = False  # the branch has no upstream
    other_branch: bool = False  # not on the default branch
    stashes: int = 0
    worktrees: int = 0


class BriefRepos(BaseModel):
    """Repos needing attention from today's check (ADR-0046): names and counts only."""

    state: SectionState
    code: str | None = None
    checked: bool = False  # whether the repositories were checked today
    checked_at: int | None = None
    total: int = 0  # repositories checked
    items: list[BriefRepo] = []  # the ones with unfinished work
    more: bool = False


class BriefMailItem(BaseModel):
    id: str
    sender: str
    subject: str
    category: str | None = None
    verdict: str


class BriefMail(BaseModel):
    """The last 24 hours of mail (ADR-0064), read on every open. Suspicious mail is counted,
    never listed; a phone gets the counts without ``items``."""

    state: SectionState
    code: str | None = None
    total: int = 0
    suspicious: int = 0
    caution: int = 0
    reply: int = 0
    bills: int = 0
    items: list[BriefMailItem] = []  # needs a reply or a bill, newest first, at most 8
    last_check: int | None = None


class BriefResponse(BaseModel):
    day: str  # the local day it was built for
    built_at: int
    jobs: BriefJobs
    inbox: BriefInbox
    projects: BriefProjects
    deadlines: BriefDeadlines
    websites: BriefWebsites | None = None  # absent from a phone's older cache
    review: BriefReview | None = None
    applications: BriefApplications | None = None
    study: BriefStudy | None = None
    repos: BriefRepos | None = None
    mail: BriefMail | None = None


router = APIRouter(prefix="/api/brief", responses=ERRORS)


def _brief(request: Request) -> BriefService:
    service: BriefService = request.app.state.brief
    return service


def _not_stopped(stops: Stops) -> None:
    if stops.status() is not None:
        raise SourceError("stopped", "clear the emergency stop at the PC first")


@router.get("", operation_id="getBrief", response_model=BriefResponse)
def get_brief(request: Request, _: CurrentSession) -> BriefResponse:
    return BriefResponse.model_validate(_brief(request).get())


@router.post(
    "/refresh", operation_id="refreshBrief", dependencies=SAME_ORIGIN, response_model=BriefResponse
)
def refresh_brief(request: Request, _: CurrentSession) -> BriefResponse:
    return BriefResponse.model_validate(_brief(request).get(refresh=True))


@router.get("/switches", operation_id="briefSwitches", response_model=BriefSwitchesResponse)
def brief_switches(request: Request, _: CurrentSession) -> BriefSwitchesResponse:
    return BriefSwitchesResponse(
        switches=[
            BriefSwitchResponse(
                name=s.switch.name,
                label=s.switch.label,
                description=s.switch.description,
                on=s.on,
                until=s.until,
                expired=s.expired,
            )
            for s in _brief(request).permission.states()
        ]
    )


@router.post(
    "/switches/{name}/disable",
    operation_id="disableBriefSwitch",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def disable_switch(name: SwitchParam, request: Request, _: CurrentSession) -> Response:
    _brief(request).permission.disable(name, actor="owner")
    return Response(status_code=204)


@router.post(
    "/switches/{name}/enable/options",
    operation_id="briefSwitchEnableOptions",
    dependencies=SAME_ORIGIN,
    response_model=EnableOptionsResponse,
)
def enable_options(
    name: SwitchParam, request: Request, _: CurrentSession, auth: Auth, stops: Stops
) -> EnableOptionsResponse:
    _not_stopped(stops)
    challenge = _brief(request).permission.enable_options(name)
    return EnableOptionsResponse(challenge=challenge, options=auth.approval_options(challenge))


@router.post(
    "/switches/{name}/enable",
    operation_id="enableBriefSwitch",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def enable_switch(
    name: SwitchParam,
    body: EnableRequest,
    request: Request,
    _: CurrentSession,
    auth: Auth,
    stops: Stops,
) -> Response:
    _not_stopped(stops)
    _brief(request).permission.enable(name, body.credential, auth)
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    # SourceError is answered by the handler api.sources installs.
    app.include_router(router)

    @app.exception_handler(BriefRefused)
    async def brief_refused(_: Request, error: BriefRefused) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
