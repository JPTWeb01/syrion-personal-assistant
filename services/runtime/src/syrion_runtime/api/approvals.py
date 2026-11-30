"""Approval cards over HTTP (SECURITY §3.2, §3.3; ADR-0004, ADR-0006).

Every route needs a dashboard session, and every POST the same-origin checks as login. A session is
not an approval: approving needs a fresh passkey assertion over the bundle hash of exactly the
selected items, which the runtime rebuilds from its own records. Denying needs only the session,
because it can only take authority away.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalItem,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.gateway.service import MAX_REASON

STATUS = {
    "not_found": 404,
    "verification_failed": 403,
    "hash_mismatch": 409,
    "expired": 409,
    "invalid_state": 409,
    "integrity_error": 500,
    "stopped": 423,  # an emergency stop is active
}


def _printable(value: str) -> str:
    value = value.strip()
    if not value or not value.isprintable():
        raise ValueError("must be printable text")
    return value


ApprovalId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
OperationHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Reason = Annotated[str, Field(min_length=1, max_length=MAX_REASON), AfterValidator(_printable)]


class ApprovalItemModel(BaseModel):
    approval_id: ApprovalId
    operation_hash: OperationHash


class SelectionRequest(BaseModel):
    # The gateway enforces the bundle limits; this only bounds the request.
    items: list[ApprovalItemModel] = Field(min_length=1, max_length=50)


class ApproveRequest(SelectionRequest):
    credential: dict[str, Any]


class DenyRequest(BaseModel):
    operation_hash: OperationHash
    reason: Reason = "denied by owner"


class ProvenanceResponse(BaseModel):
    conversation_id: str | None
    sources_read: list[str]


class ApprovalResponse(BaseModel):
    """One pending operation, with every field of the approval card."""

    approval_id: str
    operation_hash: str
    agent_id: str
    tool: str
    target: str
    params: dict[str, Any]
    scope: str
    data_read: str
    data_written_or_sent: str
    destination: str
    expected_result: str
    risks: str
    risk_tier: Literal["R0", "R1", "R2"]
    reversible: bool
    created_at: int
    expires_at: int
    provenance: ProvenanceResponse


class BundleOptionsResponse(BaseModel):
    bundle: str
    # PublicKeyCredentialRequestOptionsJSON, passed straight to the browser
    options: dict[str, Any]


class ApproveResponse(BaseModel):
    bundle: str
    approved: int


def _gateway(request: Request) -> PermissionGateway:
    gateway: PermissionGateway = request.app.state.gateway
    return gateway


Gateway = Annotated[PermissionGateway, Depends(_gateway)]


def _items(body: SelectionRequest) -> list[ApprovalItem]:
    return [ApprovalItem(i.approval_id, i.operation_hash) for i in body.items]


def approval_response(pending: PendingApproval) -> ApprovalResponse:
    op = pending.operation
    return ApprovalResponse(
        approval_id=pending.approval_id,
        operation_hash=pending.operation_hash,
        agent_id=op.agent_id,
        tool=op.tool,
        target=op.target,
        params=op.params,
        scope=op.scope,
        data_read=op.data_read,
        data_written_or_sent=op.data_written_or_sent,
        destination=op.destination,
        expected_result=op.expected_result,
        risks=op.risks,
        risk_tier=op.risk_tier.value,
        reversible=op.reversible,
        created_at=int(op.created_at.timestamp()),
        expires_at=int(op.expires_at.timestamp()),
        provenance=ProvenanceResponse(
            conversation_id=op.provenance.conversation_id,
            sources_read=list(op.provenance.sources_read),
        ),
    )


router = APIRouter(prefix="/api/approvals", responses=ERRORS)


@router.get("", operation_id="listApprovals", response_model=list[ApprovalResponse])
def list_approvals(_: CurrentSession, gateway: Gateway) -> list[ApprovalResponse]:
    return [approval_response(p) for p in gateway.list_pending()]


@router.post(
    "/options",
    operation_id="approvalOptions",
    dependencies=SAME_ORIGIN,
    response_model=BundleOptionsResponse,
)
def approval_options(
    body: SelectionRequest, _: CurrentSession, gateway: Gateway, auth: Auth
) -> BundleOptionsResponse:
    bundle = gateway.bundle_challenge(_items(body))
    return BundleOptionsResponse(bundle=bundle, options=auth.approval_options(bundle))


@router.post(
    "/approve",
    operation_id="approveBundle",
    dependencies=SAME_ORIGIN,
    response_model=ApproveResponse,
)
def approve_bundle(body: ApproveRequest, _: CurrentSession, gateway: Gateway) -> ApproveResponse:
    items = _items(body)
    bundle = gateway.approve_bundle(items, body.credential)
    return ApproveResponse(bundle=bundle, approved=len(items))


@router.post(
    "/{approval_id}/deny",
    operation_id="denyApproval",
    dependencies=SAME_ORIGIN,
    status_code=204,
)
def deny_approval(
    approval_id: Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")],
    body: DenyRequest,
    _: CurrentSession,
    gateway: Gateway,
) -> Response:
    gateway.deny(approval_id, body.operation_hash, body.reason)
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ApprovalError)
    async def approval_error(_: Request, error: ApprovalError) -> JSONResponse:
        # Only the code: details can name internal state and stay in the server log.
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
