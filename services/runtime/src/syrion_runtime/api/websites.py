"""The Websites page (ADR-0039): the owner's sites and their checks, on the PC only.

Every route needs a dashboard session and every POST the same-origin checks. Adding a site needs a
fresh assertion from one of the PC's passkeys over a challenge naming the address, and is refused
during an emergency stop, like Check now. Ticking, unticking, how often and removing need only the
session. The relay never forwards these routes: a paired phone sees the sites only in the brief.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.websites.service import CheckView, SiteView, WebsiteError, WebsiteService

SiteParam = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
WebsiteState = Literal["up", "soon", "expiring", "down"]
STATUS = {
    "unknown_site": 404,
    "already_added": 409,
    "too_many": 409,
    "verification_failed": 403,
    "too_soon": 429,
    "stopped": 423,
}


class WebsiteCheckResponse(BaseModel):
    checked_at: int
    state: WebsiteState
    status: int | None
    ms: int | None
    cert_days: int | None
    detail: str | None


class WebsiteResponse(BaseModel):
    id: str
    url: str
    enabled: bool
    every: Literal[900, 3600, 21600, 86400]
    added_at: int
    last: WebsiteCheckResponse | None
    history: list[WebsiteCheckResponse]  # oldest first, at most 24


class WebsitesResponse(BaseModel):
    sites: list[WebsiteResponse]


class AddWebsiteOptionsRequest(BaseModel):
    url: str = Field(min_length=1, max_length=270)


class AddWebsiteOptionsResponse(BaseModel):
    url: str  # the address as it will be stored, https://<host>
    challenge: str
    options: dict[str, Any]  # PublicKeyCredentialRequestOptionsJSON, passed to the browser


class AddWebsiteRequest(BaseModel):
    url: str = Field(min_length=1, max_length=270)
    credential: dict[str, Any]


class ChangeWebsiteRequest(BaseModel):
    enabled: bool | None = None
    every: Literal[900, 3600, 21600, 86400] | None = None


router = APIRouter(prefix="/api/websites", responses=ERRORS)


def _websites(request: Request) -> WebsiteService:
    service: WebsiteService = request.app.state.websites
    return service


def _check(view: CheckView) -> WebsiteCheckResponse:
    return WebsiteCheckResponse.model_validate(view, from_attributes=True)


def _site(view: SiteView) -> WebsiteResponse:
    return WebsiteResponse(
        id=view.id,
        url=view.url,
        enabled=view.enabled,
        every=view.every,  # the table holds only the four
        added_at=view.added_at,
        last=_check(view.last) if view.last is not None else None,
        history=[_check(check) for check in view.history],
    )


@router.get("", operation_id="listWebsites", response_model=WebsitesResponse)
def list_websites(request: Request, _: CurrentSession) -> WebsitesResponse:
    return WebsitesResponse(sites=[_site(view) for view in _websites(request).sites()])


@router.post(
    "/add/options",
    operation_id="addWebsiteOptions",
    dependencies=SAME_ORIGIN,
    response_model=AddWebsiteOptionsResponse,
)
def add_options(
    body: AddWebsiteOptionsRequest, request: Request, _: CurrentSession, auth: Auth
) -> AddWebsiteOptionsResponse:
    url, challenge = _websites(request).add_options(body.url)
    return AddWebsiteOptionsResponse(
        url=url, challenge=challenge, options=auth.approval_options(challenge)
    )


@router.post(
    "/add", operation_id="addWebsite", dependencies=SAME_ORIGIN, response_model=WebsiteResponse
)
def add_website(
    body: AddWebsiteRequest, request: Request, _: CurrentSession, auth: Auth
) -> WebsiteResponse:
    return _site(_websites(request).add(body.url, body.credential, auth))


@router.post(
    "/{site_id}",
    operation_id="changeWebsite",
    dependencies=SAME_ORIGIN,
    response_model=WebsiteResponse,
)
def change_website(
    site_id: SiteParam, body: ChangeWebsiteRequest, request: Request, _: CurrentSession
) -> WebsiteResponse:
    return _site(_websites(request).change(site_id, enabled=body.enabled, every=body.every))


@router.post(
    "/{site_id}/check",
    operation_id="checkWebsite",
    dependencies=SAME_ORIGIN,
    response_model=WebsiteResponse,
)
def check_website(site_id: SiteParam, request: Request, _: CurrentSession) -> WebsiteResponse:
    return _site(_websites(request).check_now(site_id))


@router.post(
    "/{site_id}/remove",
    operation_id="removeWebsite",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def remove_website(site_id: SiteParam, request: Request, _: CurrentSession) -> Response:
    _websites(request).remove(site_id)
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(WebsiteError)
    async def website_error(_: Request, error: WebsiteError) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
