"""Settings -> Sources: the switches for the vault and each cloud provider (ADR-0029).

Every route needs a dashboard session, and every POST the same-origin checks as login. Turning a
source off needs only the session, because it only takes authority away. Turning one on needs a
fresh assertion from one of the PC's passkeys over a challenge naming the source and its current
state, and is refused while an emergency stop is active.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.api.stop import Stops
from syrion_runtime.sources import SourceError, Sources

STATUS = {
    "unknown_source": 404,
    "unknown_switch": 404,
    "source_off": 409,
    "already_on": 409,
    "verification_failed": 403,
    "stopped": 423,
}

SourceParam = Annotated[str, PathParam(pattern=r"^[a-z]{1,32}$")]


class SourceResponse(BaseModel):
    name: str
    label: str
    description: str
    enabled: bool


class EnableOptionsResponse(BaseModel):
    challenge: str
    # PublicKeyCredentialRequestOptionsJSON, passed straight to the browser
    options: dict[str, Any]


class EnableRequest(BaseModel):
    credential: dict[str, Any]


router = APIRouter(prefix="/api/sources", responses=ERRORS)


def _sources(request: Request) -> Sources:
    sources: Sources = request.app.state.sources
    return sources


def _not_stopped(stops: Stops) -> None:
    if stops.status() is not None:
        raise SourceError("stopped", "clear the emergency stop at the PC first")


@router.get("", operation_id="listSources", response_model=list[SourceResponse])
def list_sources(request: Request, _: CurrentSession) -> list[SourceResponse]:
    return [
        SourceResponse(
            name=s.info.name, label=s.info.label, description=s.info.description, enabled=s.enabled
        )
        for s in _sources(request).states()
    ]


@router.post(
    "/{name}/disable",
    operation_id="disableSource",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def disable_source(name: SourceParam, request: Request, _: CurrentSession) -> Response:
    _sources(request).disable(name, actor="owner")
    return Response(status_code=204)


@router.post(
    "/{name}/enable/options",
    operation_id="sourceEnableOptions",
    dependencies=SAME_ORIGIN,
    response_model=EnableOptionsResponse,
)
def enable_options(
    name: SourceParam, request: Request, _: CurrentSession, auth: Auth, stops: Stops
) -> EnableOptionsResponse:
    _not_stopped(stops)
    challenge = _sources(request).enable_options(name)
    return EnableOptionsResponse(challenge=challenge, options=auth.approval_options(challenge))


@router.post(
    "/{name}/enable",
    operation_id="enableSource",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def enable_source(
    name: SourceParam,
    body: EnableRequest,
    request: Request,
    _: CurrentSession,
    auth: Auth,
    stops: Stops,
) -> Response:
    _not_stopped(stops)
    _sources(request).enable(name, body.credential, auth)
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(SourceError)
    async def source_error(_: Request, error: SourceError) -> JSONResponse:
        # Only the code, like the approval routes.
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
