"""Pairing devices through the relay, from the local dashboard (ADR-0025).

Every route needs a dashboard session, and every POST the same-origin checks. Starting a pairing
only shows a QR code; nothing is paired until the owner types the phone's code here and signs with
a local passkey. The pairing's secret is in the QR code's URL and nowhere else.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.relay_client.devices import DeviceError, DeviceStore
from syrion_runtime.relay_client.integrity import IntegrityMonitor
from syrion_runtime.relay_client.pairing import PairingError, PairingService

STATUS = {
    "relay_not_configured": 503,
    "no_pairing": 404,
    "not_found": 404,
    "wrong_state": 409,
    "code_mismatch": 403,
    "verification_failed": 403,
    "already_registered": 409,
}


class PairingResponse(BaseModel):
    state: str | None
    # The QR code's URL. Its fragment holds the pairing secret: shown, never stored or logged.
    url: str | None
    expires_at: int | None
    label: str | None
    device: str | None
    reason: str | None


class ConfirmOptionsResponse(BaseModel):
    options: dict[str, Any]


class ConfirmRequest(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")
    credential: dict[str, Any]


class PairedResponse(BaseModel):
    device: str
    passkey_id: str
    label: str


class DeviceResponse(BaseModel):
    id: str
    label: str
    passkey_id: str
    created_at: int


class SiteResponse(BaseModel):
    """The relay site's last integrity check (ADR-0027). ``state`` is null when the relay isn't
    running here."""

    state: str | None
    verified: bool
    checked_at: int | None
    commit: str | None
    detail: str | None
    files: list[str]


class _RelayError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _pairing(request: Request) -> PairingService:
    service: PairingService | None = getattr(request.app.state, "pairing", None)
    if service is None:
        raise _RelayError("relay_not_configured")
    return service


def _devices(request: Request) -> DeviceStore:
    store: DeviceStore = request.app.state.devices
    return store


Pairing = Annotated[PairingService, Depends(_pairing)]
Devices = Annotated[DeviceStore, Depends(_devices)]

router = APIRouter(prefix="/api/relay", responses=ERRORS)


def _response(service: PairingService) -> PairingResponse:
    status = service.status()
    return PairingResponse(
        state=status.state,
        url=status.url,
        expires_at=status.expires_at,
        label=status.label,
        device=status.device,
        reason=status.reason,
    )


@router.get("/pairing", operation_id="getPairing", response_model=PairingResponse)
def get_pairing(_: CurrentSession, service: Pairing) -> PairingResponse:
    return _response(service)


@router.post(
    "/pairing",
    operation_id="startPairing",
    dependencies=SAME_ORIGIN,
    response_model=PairingResponse,
)
def start_pairing(_: CurrentSession, service: Pairing) -> PairingResponse:
    service.start()
    return _response(service)


@router.post(
    "/pairing/options",
    operation_id="pairingConfirmOptions",
    dependencies=SAME_ORIGIN,
    response_model=ConfirmOptionsResponse,
)
def confirm_options(_: CurrentSession, service: Pairing) -> ConfirmOptionsResponse:
    return ConfirmOptionsResponse(options=service.confirm_options())


@router.post(
    "/pairing/confirm",
    operation_id="confirmPairing",
    dependencies=SAME_ORIGIN,
    response_model=PairedResponse,
)
def confirm_pairing(body: ConfirmRequest, _: CurrentSession, service: Pairing) -> PairedResponse:
    paired = service.confirm(body.code, body.credential)
    return PairedResponse(device=paired.device, passkey_id=paired.passkey_id, label=paired.label)


@router.post(
    "/pairing/cancel",
    operation_id="cancelPairing",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def cancel_pairing(_: CurrentSession, service: Pairing) -> None:
    service.cancel()


@router.get("/devices", operation_id="listRelayDevices", response_model=list[DeviceResponse])
def list_devices(_: CurrentSession, devices: Devices) -> list[DeviceResponse]:
    return [
        DeviceResponse(id=d.id, label=d.label, passkey_id=d.passkey_id, created_at=d.created_at)
        for d in devices.devices()
    ]


@router.post(
    "/devices/{device_id}/revoke",
    operation_id="revokeRelayDevice",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def revoke_device(
    request: Request,
    device_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")],
    _: CurrentSession,
    devices: Devices,
) -> None:
    devices.revoke(device_id)
    client = getattr(request.app.state, "relay_client", None)
    if client is not None:
        client.changed()


@router.get("/site", operation_id="getRelaySite", response_model=SiteResponse)
def get_site(request: Request, _: CurrentSession) -> SiteResponse:
    monitor: IntegrityMonitor | None = getattr(request.app.state, "site_monitor", None)
    if monitor is None:
        return SiteResponse(
            state=None, verified=False, checked_at=None, commit=None, detail=None, files=[]
        )
    status = monitor.status()
    return SiteResponse(
        state=status.state.value,
        verified=monitor.verified(),
        checked_at=status.checked_at,
        commit=status.commit,
        detail=status.detail,
        files=list(status.files),
    )


def install(app: FastAPI) -> None:
    app.include_router(router)

    async def error(_: Request, exc: Exception) -> JSONResponse:
        code = getattr(exc, "code", "error")
        return JSONResponse({"error": code}, status_code=STATUS.get(code, 400))

    for kind in (_RelayError, PairingError, DeviceError):
        app.add_exception_handler(kind, error)
