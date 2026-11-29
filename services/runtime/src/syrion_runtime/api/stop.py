"""Emergency stop over HTTP (SECURITY §9, ADR-0015).

Every route needs a dashboard session, and every POST the same-origin checks. Engaging a stop needs
only the session, because it can only take authority away. Resuming needs a fresh passkey assertion
over the resume challenge of the active stop, which the runtime rebuilds from its own records.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.gateway import EmergencyStops, InFlight, StopError
from syrion_runtime.gateway.stop import MAX_STOP_REASON, check_reason

STATUS = {"not_stopped": 409, "stale_stop": 409, "verification_failed": 403}


def _reason(value: str | None) -> str | None:
    return check_reason(value)


StopId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class EngageRequest(BaseModel):
    reason: Annotated[str | None, Field(max_length=MAX_STOP_REASON), AfterValidator(_reason)] = None


class InFlightResponse(BaseModel):
    approval_id: str
    agent_id: str
    tool: str
    consumed_at: int


class StopStatusResponse(BaseModel):
    stopped: bool
    stop_id: str | None
    source: str | None
    reason: str | None
    engaged_at: int | None
    in_flight: list[InFlightResponse]


class EngageResponse(BaseModel):
    stop_id: str
    already_stopped: bool
    cancelled: int
    in_flight: list[InFlightResponse]


class ResumeOptionsResponse(BaseModel):
    stop_id: str
    challenge: str
    # PublicKeyCredentialRequestOptionsJSON, passed straight to the browser
    options: dict[str, Any]


class ResumeRequest(BaseModel):
    stop_id: StopId
    credential: dict[str, Any]


def _stops(request: Request) -> EmergencyStops:
    stops: EmergencyStops = request.app.state.stops
    return stops


Stops = Annotated[EmergencyStops, Depends(_stops)]


def _in_flight(items: list[InFlight]) -> list[InFlightResponse]:
    return [
        InFlightResponse(
            approval_id=i.approval_id, agent_id=i.agent_id, tool=i.tool, consumed_at=i.consumed_at
        )
        for i in items
    ]


router = APIRouter(prefix="/api/stop", responses=ERRORS)


@router.get("", operation_id="getStopStatus", response_model=StopStatusResponse)
def stop_status(_: CurrentSession, stops: Stops) -> StopStatusResponse:
    state = stops.status()
    if state is None:
        return StopStatusResponse(
            stopped=False, stop_id=None, source=None, reason=None, engaged_at=None, in_flight=[]
        )
    return StopStatusResponse(
        stopped=True,
        stop_id=state.stop_id,
        source=state.source,
        reason=state.reason,
        engaged_at=state.engaged_at,
        in_flight=_in_flight(state.in_flight),
    )


@router.post("", operation_id="engageStop", dependencies=SAME_ORIGIN, response_model=EngageResponse)
def engage_stop(body: EngageRequest, session: CurrentSession, stops: Stops) -> EngageResponse:
    result = stops.engage("dashboard", body.reason, actor=f"passkey:{session.passkey_id}")
    return EngageResponse(
        stop_id=result.stop_id,
        already_stopped=result.already_stopped,
        cancelled=result.cancelled,
        in_flight=_in_flight(result.in_flight),
    )


@router.post(
    "/resume/options",
    operation_id="resumeOptions",
    dependencies=SAME_ORIGIN,
    response_model=ResumeOptionsResponse,
)
def resume_options(_: CurrentSession, stops: Stops, auth: Auth) -> ResumeOptionsResponse:
    stop_id, challenge = stops.resume_challenge()
    return ResumeOptionsResponse(
        stop_id=stop_id, challenge=challenge, options=auth.approval_options(challenge)
    )


@router.post("/resume", operation_id="resumeStop", dependencies=SAME_ORIGIN, status_code=204)
def resume_stop(body: ResumeRequest, _: CurrentSession, stops: Stops) -> None:
    stops.resume(body.stop_id, body.credential)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(StopError)
    async def stop_error(_: Request, error: StopError) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
