"""Wake Syrion by voice (ADR-0058): the switch, and the Chat page's question "should I wake?".

Every route needs a dashboard session and every POST the same-origin checks. Turning it on needs a
fresh assertion from one of the PC's passkeys (each prompt works once, for 5 minutes) and is
refused during an emergency stop; turning it off needs only the session. The relay forwards none
of these routes, so a phone can neither turn the PC's microphone on nor see whether it is.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.voice.wake import WakeListener, WakeRefused

router = APIRouter(prefix="/api/voice/wake", responses=ERRORS)

STATUS = {"verification_failed": 403, "no_challenge": 409, "stopped": 423}


class WakeStatusResponse(BaseModel):
    on: bool
    # off; listening; paused (a stop, Hands-free on a Chat page, or just after a wake);
    # unavailable (not Windows, no speech-to-text model, or no microphone)
    state: Literal["off", "listening", "paused", "unavailable"]


class WakeOptionsResponse(BaseModel):
    challenge: str
    options: dict[str, Any]  # PublicKeyCredentialRequestOptionsJSON, passed to the browser


class WakeOnRequest(BaseModel):
    credential: dict[str, Any]


class WakePollResponse(BaseModel):
    wake: bool  # "Syrion" was just heard: start Hands-free as if this page had heard it


def _wake(request: Request) -> WakeListener:
    listener: WakeListener = request.app.state.wake
    return listener


def _status(listener: WakeListener) -> WakeStatusResponse:
    return WakeStatusResponse(on=listener.on, state=listener.state())


@router.get("", operation_id="getWakeStatus", response_model=WakeStatusResponse)
def wake_status(request: Request, _: CurrentSession) -> WakeStatusResponse:
    return _status(_wake(request))


@router.post(
    "/on/options",
    operation_id="wakeOnOptions",
    response_model=WakeOptionsResponse,
    dependencies=SAME_ORIGIN,
)
def on_options(request: Request, _: CurrentSession, auth: Auth) -> WakeOptionsResponse:
    challenge = _wake(request).on_options()
    return WakeOptionsResponse(challenge=challenge, options=auth.approval_options(challenge))


@router.post(
    "/on", operation_id="wakeOn", response_model=WakeStatusResponse, dependencies=SAME_ORIGIN
)
def turn_on(
    body: WakeOnRequest, request: Request, _: CurrentSession, auth: Auth
) -> WakeStatusResponse:
    listener = _wake(request)
    listener.on_confirmed(body.credential, auth)
    return _status(listener)


@router.post("/off", operation_id="wakeOff", status_code=204, dependencies=SAME_ORIGIN)
def turn_off(request: Request, _: CurrentSession) -> Response:
    _wake(request).turn_off("session")
    return Response(status_code=204)


@router.get("/poll", operation_id="pollWake", response_model=WakePollResponse)
def poll(request: Request, _: CurrentSession, hands_free: bool = False) -> WakePollResponse:
    """Asked every 2 s by a Chat page on this PC; it tells the listener that page is open."""
    return WakePollResponse(wake=_wake(request).poll(hands_free=hands_free))


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(WakeRefused)
    async def wake_refused(_: Request, error: WakeRefused) -> JSONResponse:
        return JSONResponse(
            {"error": error.code, "detail": error.detail},
            status_code=STATUS.get(error.code, 400),
        )
