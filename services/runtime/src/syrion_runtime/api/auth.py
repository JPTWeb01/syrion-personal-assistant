"""Passkey login, sessions and the audit log over HTTP (SECURITY §7, §10).

The session cookie is HttpOnly and SameSite=Strict, scoped to ``/api``. It is not marked Secure
because the runtime is plain HTTP on loopback only (S-15), where nothing can observe it in transit.

Every POST must carry an ``Origin`` header naming one of the runtime's own origins and a JSON body,
so a form on another site cannot drive it even if the cookie were somehow sent.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from syrion_runtime.audit import verify_chain
from syrion_runtime.auth import AuthError, Ceremony, PasskeyAuth, PasskeyInfo, SessionInfo
from syrion_runtime.auth.service import SESSION_MAX
from syrion_runtime.storage.models import AuditEvent

COOKIE = "syrion_session"
COOKIE_PATH = "/api"
MAX_BODY = 64 * 1024

STATUS = {
    "unauthenticated": 401,
    "not_found": 404,
    "last_passkey": 409,
    "rate_limited": 429,
    "invalid_request": 400,
}


# -- models -----------------------------------------------------------------------------------


class ErrorResponse(BaseModel):
    error: str


class EnrollOptionsRequest(BaseModel):
    code: str = Field(max_length=32)


class CeremonyResponse(BaseModel):
    challenge_id: str
    # PublicKeyCredentialCreationOptionsJSON / RequestOptionsJSON, passed straight to the browser
    options: dict[str, Any]


class EnrollVerifyRequest(BaseModel):
    challenge_id: str = Field(max_length=64)
    credential: dict[str, Any]
    label: str = Field(max_length=64)


class LoginVerifyRequest(BaseModel):
    challenge_id: str = Field(max_length=64)
    credential: dict[str, Any]


class PasskeyResponse(BaseModel):
    id: str
    label: str
    created_at: int
    last_used_at: int | None
    revoked_at: int | None
    current: bool = False


class SessionResponse(BaseModel):
    passkey_id: str
    passkey_label: str
    created_at: int
    expires_at: int
    idle_expires_at: int


class RevokeResponse(BaseModel):
    sessions_ended: int


class AuditEventResponse(BaseModel):
    seq: int
    ts: int
    type: str
    actor: str
    approval_id: str | None
    operation_hash: str | None
    data: dict[str, Any]
    hash: str


class AuditPageResponse(BaseModel):
    events: list[AuditEventResponse]
    next_before: int | None


class AuditVerifyResponse(BaseModel):
    status: Literal["ok", "broken"]
    count: int
    head_seq: int
    head_hash: str
    problem: str | None
    problem_seq: int | None


# -- dependencies -----------------------------------------------------------------------------


def _auth(request: Request) -> PasskeyAuth:
    auth: PasskeyAuth = request.app.state.auth
    return auth


def require_same_origin(request: Request) -> None:
    """CSRF guard for every POST: our own Origin, a JSON body, and a sane size."""
    origin = request.headers.get("origin", "").lower().rstrip("/")
    if origin not in request.app.state.post_origins:
        raise AuthError("invalid_origin")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise AuthError("invalid_request")
    length = request.headers.get("content-length")
    if length is None or not length.isdigit() or int(length) > MAX_BODY:
        raise AuthError("invalid_request")


def require_session(request: Request) -> SessionInfo:
    session = _auth(request).authenticate(request.cookies.get(COOKIE))
    if session is None:
        raise AuthError("unauthenticated")
    return session


Auth = Annotated[PasskeyAuth, Depends(_auth)]
CurrentSession = Annotated[SessionInfo, Depends(require_session)]
SAME_ORIGIN = [Depends(require_same_origin)]
ERRORS: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorResponse} for status in (400, 401, 403, 404, 409, 429)
}


def _ceremony(ceremony: Ceremony) -> CeremonyResponse:
    return CeremonyResponse(challenge_id=ceremony.challenge_id, options=ceremony.options)


def _passkey(passkey: PasskeyInfo, current: str | None = None) -> PasskeyResponse:
    return PasskeyResponse(
        id=passkey.id,
        label=passkey.label,
        created_at=passkey.created_at,
        last_used_at=passkey.last_used_at,
        revoked_at=passkey.revoked_at,
        current=passkey.id == current,
    )


def _session(session: SessionInfo) -> SessionResponse:
    return SessionResponse(
        passkey_id=session.passkey_id,
        passkey_label=session.passkey_label,
        created_at=session.created_at,
        expires_at=session.expires_at,
        idle_expires_at=session.idle_expires_at,
    )


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, samesite="strict")


# -- routes -----------------------------------------------------------------------------------

router = APIRouter(prefix="/api", responses=ERRORS)


@router.post(
    "/auth/enroll/options",
    operation_id="enrollOptions",
    dependencies=SAME_ORIGIN,
    response_model=CeremonyResponse,
)
def enroll_options(body: EnrollOptionsRequest, auth: Auth) -> CeremonyResponse:
    return _ceremony(auth.begin_registration(body.code))


@router.post(
    "/auth/enroll/verify",
    operation_id="enrollVerify",
    dependencies=SAME_ORIGIN,
    response_model=PasskeyResponse,
)
def enroll_verify(body: EnrollVerifyRequest, auth: Auth) -> PasskeyResponse:
    return _passkey(auth.finish_registration(body.challenge_id, body.credential, body.label))


@router.post(
    "/auth/login/options",
    operation_id="loginOptions",
    dependencies=SAME_ORIGIN,
    response_model=CeremonyResponse,
)
def login_options(auth: Auth) -> CeremonyResponse:
    return _ceremony(auth.begin_login())


@router.post(
    "/auth/login/verify",
    operation_id="loginVerify",
    dependencies=SAME_ORIGIN,
    response_model=SessionResponse,
)
def login_verify(body: LoginVerifyRequest, auth: Auth, response: Response) -> SessionResponse:
    new = auth.finish_login(body.challenge_id, body.credential)
    response.set_cookie(
        COOKIE,
        new.token,
        max_age=SESSION_MAX,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
    )
    session = auth.authenticate(new.token)
    if session is None:  # pragma: no cover - a session that ends the moment it starts
        raise AuthError("unauthenticated")
    return _session(session)


@router.post("/auth/logout", operation_id="logout", dependencies=SAME_ORIGIN, status_code=204)
def logout(request: Request, auth: Auth) -> Response:
    auth.logout(request.cookies.get(COOKIE))
    response = Response(status_code=204)
    _clear_cookie(response)
    return response


@router.get("/auth/session", operation_id="getSession", response_model=SessionResponse)
def get_session(session: CurrentSession) -> SessionResponse:
    return _session(session)


@router.get("/passkeys", operation_id="listPasskeys", response_model=list[PasskeyResponse])
def list_passkeys(session: CurrentSession, auth: Auth) -> list[PasskeyResponse]:
    return [_passkey(p, session.passkey_id) for p in auth.list_passkeys()]


@router.post(
    "/passkeys/{passkey_id}/revoke",
    operation_id="revokePasskey",
    dependencies=SAME_ORIGIN,
    response_model=RevokeResponse,
)
def revoke_passkey(
    passkey_id: str, session: CurrentSession, auth: Auth, response: Response
) -> RevokeResponse:
    ended = auth.revoke_passkey(passkey_id, keep_one=True)
    if passkey_id == session.passkey_id:
        _clear_cookie(response)
    return RevokeResponse(sessions_ended=ended)


@router.get("/audit", operation_id="listAuditEvents", response_model=AuditPageResponse)
def list_audit_events(
    request: Request,
    _: CurrentSession,
    before: Annotated[int | None, Query(ge=2)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AuditPageResponse:
    query = select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(limit + 1)
    if before is not None:
        query = query.where(AuditEvent.seq < before)
    with request.app.state.engine.connect() as connection:
        rows = connection.execute(query).all()
    events = [
        AuditEventResponse(
            seq=row.seq,
            ts=row.ts,
            type=row.type,
            actor=row.actor,
            approval_id=row.approval_id,
            operation_hash=row.operation_hash,
            data=json.loads(row.data),
            hash=row.hash,
        )
        for row in rows[:limit]
    ]
    more = len(rows) > limit
    return AuditPageResponse(events=events, next_before=events[-1].seq if more else None)


@router.get("/audit/verify", operation_id="verifyAuditChain", response_model=AuditVerifyResponse)
def verify_audit_chain(request: Request, _: CurrentSession) -> AuditVerifyResponse:
    with request.app.state.engine.connect() as connection:
        result = verify_chain(connection)
    return AuditVerifyResponse(
        status="ok" if result.ok else "broken",
        count=result.count,
        head_seq=result.head_seq,
        head_hash=result.head_hash,
        problem=result.problem,
        problem_seq=result.problem_seq,
    )


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(AuthError)
    async def auth_error(_: Request, error: AuthError) -> JSONResponse:
        status = 403 if error.code == "invalid_origin" else STATUS.get(error.code, 400)
        response = JSONResponse({"error": error.code}, status_code=status)
        if error.code == "unauthenticated":
            _clear_cookie(response)
        return response
