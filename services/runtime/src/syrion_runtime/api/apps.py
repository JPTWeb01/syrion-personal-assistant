"""Macro settings (ADR-0057): what Chat may open by name (apps, websites, documents and
folders), changed on the PC only.

Every route needs a dashboard session and every POST the same-origin checks. Adding needs a fresh
assertion from one of the PC's passkeys over a challenge naming the entry and a one-time number
(each prompt works once, for 5 minutes), and is refused during an emergency stop. Removing and
choosing the browser need only the session: removing only takes permission away, and the browser
is one of those installed. The relay never forwards these routes, so a phone can't change them.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.tools.apps import BROWSERS, App, AppRefused, AppsStore, start_menu

STATUS = {
    "too_many": 409,
    "verification_failed": 403,
    "no_challenge": 409,
    "not_listed": 404,
    "stopped": 423,
}

Kind = Literal["app", "site", "file", "folder"]
BrowserChoice = Literal["default", "chrome", "edge", "firefox"]


class AppResponse(BaseModel):
    name: str
    kind: Kind
    target: str  # the program's path or the website's address
    found: bool  # false when the program is no longer there


class BrowserResponse(BaseModel):
    id: BrowserChoice
    label: str


class AppsResponse(BaseModel):
    apps: list[AppResponse]
    browser: BrowserChoice
    browsers: list[BrowserResponse]  # "default" first, then those installed


class ShortcutResponse(BaseModel):
    name: str
    path: str


class ShortcutsResponse(BaseModel):
    shortcuts: list[ShortcutResponse]


class AddAppOptionsRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    kind: Kind
    target: str = Field(min_length=1, max_length=2048)


class AddAppOptionsResponse(BaseModel):
    app: AppResponse  # as it will be stored
    challenge: str
    options: dict[str, Any]  # PublicKeyCredentialRequestOptionsJSON, passed to the browser


class AddAppRequest(AddAppOptionsRequest):
    credential: dict[str, Any]


class RemoveAppRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class BrowserRequest(BaseModel):
    browser: BrowserChoice


router = APIRouter(prefix="/api/apps", responses=ERRORS)


def _apps(request: Request) -> AppsStore:
    store: AppsStore = request.app.state.apps
    return store


def _app(store: AppsStore, app: App) -> AppResponse:
    return AppResponse(name=app.name, kind=app.kind, target=app.target, found=store.is_present(app))


@router.get("", operation_id="listApps", response_model=AppsResponse)
def list_apps(request: Request, _: CurrentSession) -> AppsResponse:
    store = _apps(request)
    installed = store.browsers()
    browsers = [BrowserResponse(id="default", label="Windows' default browser")]
    browsers += [
        BrowserResponse(id=browser, label=label)
        for browser, (label, _) in BROWSERS.items()
        if browser in installed
    ]
    return AppsResponse(
        apps=[_app(store, app) for app in store.apps()],
        browser=store.browser(),
        browsers=browsers,
    )


@router.get("/shortcuts", operation_id="listAppShortcuts", response_model=ShortcutsResponse)
def list_shortcuts(_: CurrentSession) -> ShortcutsResponse:
    return ShortcutsResponse(
        shortcuts=[ShortcutResponse(name=s.name, path=s.path) for s in start_menu()]
    )


@router.post(
    "/add/options",
    operation_id="addAppOptions",
    dependencies=SAME_ORIGIN,
    response_model=AddAppOptionsResponse,
)
def add_options(
    body: AddAppOptionsRequest, request: Request, _: CurrentSession, auth: Auth
) -> AddAppOptionsResponse:
    store = _apps(request)
    app, challenge = store.add_options(body.name, body.kind, body.target)
    return AddAppOptionsResponse(
        app=_app(store, app), challenge=challenge, options=auth.approval_options(challenge)
    )


@router.post("/add", operation_id="addApp", dependencies=SAME_ORIGIN, response_model=AppResponse)
def add_app(body: AddAppRequest, request: Request, _: CurrentSession, auth: Auth) -> AppResponse:
    store = _apps(request)
    app = store.add_confirmed(body.name, body.kind, body.target, body.credential, auth)
    return _app(store, app)


@router.post("/remove", operation_id="removeApp", dependencies=SAME_ORIGIN, status_code=204)
def remove_app(body: RemoveAppRequest, request: Request, _: CurrentSession) -> Response:
    if _apps(request).remove(body.name) is None:
        raise AppRefused("not_listed", "that app is not on the list")
    return Response(status_code=204)


@router.post("/browser", operation_id="setAppBrowser", dependencies=SAME_ORIGIN, status_code=204)
def set_browser(body: BrowserRequest, request: Request, _: CurrentSession) -> Response:
    _apps(request).set_browser(body.browser)
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(AppRefused)
    async def app_refused(_: Request, error: AppRefused) -> JSONResponse:
        # Only the code, like the other Settings routes.
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
