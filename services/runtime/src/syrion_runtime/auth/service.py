"""Passkey enrollment, login and dashboard sessions (SECURITY §7).

- A passkey can only be added with a one-time code printed by ``syrion passkey enroll``, so adding
  one needs a shell on this PC. The same command is the recovery path.
- Every WebAuthn ceremony requires user verification (PIN or biometric). Challenges are random,
  valid for two minutes and usable once, whatever the outcome.
- Session tokens live only in the browser's cookie; the database holds their SHA-256. Sessions end
  after 15 minutes idle and 8 hours in total, and when their passkey is revoked.
- Every enrollment, registration, login, logout, failure and revocation is an audit event, written
  in the transaction that makes the change. Repeated failures pause login for five minutes.
- Approvals (ADR-0004) are passkey assertions whose challenge is the bundle hash of the selected
  operations. They are checked inside the gateway's approval transaction (``verify_approval``).
- A passkey for the relay's RP ID (ADR-0025) is registered by pairing a device, not with a code:
  the pairing secret plays the code's part, and the owner confirms the pairing with a local
  passkey. Such passkeys never log in to the local dashboard, but they can sign approvals sent
  through the relay (``MultiRPApprovalVerifier``).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from sqlalchemy import Connection, Engine, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, decode_credential_public_key
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.decode_credential_public_key import DecodedEC2PublicKey, DecodedRSAPublicKey
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from syrion_runtime.audit.chain import append_event
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.storage.models import (
    AuditEvent,
    AuthChallenge,
    Enrollment,
    Passkey,
    RuntimeMeta,
    Session,
)

Clock = Callable[[], datetime]

ENROLLMENT_TTL = 10 * 60
CHALLENGE_TTL = 2 * 60
CEREMONY_TIMEOUT_MS = 60_000
SESSION_IDLE = 15 * 60
SESSION_MAX = 8 * 60 * 60
TOUCH_INTERVAL = 60
FAILURE_WINDOW = 5 * 60
MAX_FAILURES = 10
CHALLENGE_WINDOW = 60
MAX_CHALLENGES = 30
MAX_LABEL = 64
MAX_TOKEN = 128

OWNER = "owner"
UNKNOWN_CLIENT = "unknown-client"
RUNTIME = "runtime"
FAILURE_EVENTS = ("auth.login_failed", "auth.enrollment_refused")
USER_HANDLE_KEY = "webauthn_user_handle"
ALGORITHMS = [
    COSEAlgorithmIdentifier.EDDSA,
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]

# The relay accepts only these (ADR-0024), so remote passkeys are limited to them.
RELAY_ALGORITHMS = [
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]

# Crockford base32: no I, L, O or U, so a code read aloud or typed by hand is unambiguous.
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 10  # 50 bits; with the failure limit, guessing is hopeless
_CODE = re.compile(rf"^[{CODE_ALPHABET}]{{{CODE_LENGTH}}}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")


class AuthError(Exception):
    """A refused auth step. ``code`` is safe to return to the browser and to log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class EnrollmentCode:
    code: str  # shown once, formatted XXXXX-XXXXX
    expires_at: int


@dataclass(frozen=True, slots=True)
class Ceremony:
    challenge_id: str
    options: dict[str, Any]


@dataclass(frozen=True, slots=True)
class NewSession:
    token: str
    passkey_id: str
    expires_at: int


@dataclass(frozen=True, slots=True)
class _StoredPasskey:
    id: str
    public_key: bytes
    sign_count: int


@dataclass(frozen=True, slots=True)
class SessionInfo:
    passkey_id: str
    passkey_label: str
    created_at: int
    expires_at: int
    idle_expires_at: int


@dataclass(frozen=True, slots=True)
class PasskeyInfo:
    id: str
    label: str
    created_at: int
    last_used_at: int | None
    revoked_at: int | None


@dataclass(frozen=True, slots=True)
class PairedRegistration:
    """A verified registration from a device being paired, not yet stored."""

    credential_id: bytes
    public_key: bytes  # COSE_Key
    sign_count: int
    backed_up: bool


def cose_to_pem(cose: bytes) -> str:
    """A COSE ES256 or RS256 key as a PEM SubjectPublicKeyInfo, the form the relay stores."""
    decoded = decode_credential_public_key(cose)
    key: ec.EllipticCurvePublicKey | rsa.RSAPublicKey
    if isinstance(decoded, DecodedEC2PublicKey) and (
        decoded.alg == COSEAlgorithmIdentifier.ECDSA_SHA_256
    ):
        key = ec.EllipticCurvePublicNumbers(
            int.from_bytes(decoded.x, "big"), int.from_bytes(decoded.y, "big"), ec.SECP256R1()
        ).public_key()
    elif isinstance(decoded, DecodedRSAPublicKey) and (
        decoded.alg == COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256
    ):
        key = rsa.RSAPublicNumbers(
            int.from_bytes(decoded.e, "big"), int.from_bytes(decoded.n, "big")
        ).public_key()
    else:
        raise ValueError("only ES256 and RS256 keys can go to the relay")
    return key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


class MultiRPApprovalVerifier:
    """Approvals signed with a passkey of any configured RP ID: the local dashboard's, and the
    relay's once devices are paired. Each assertion is checked against its own passkey's RP ID and
    origins, so a remote passkey's signature made for the local origin, or the reverse, fails."""

    def __init__(self, *auths: PasskeyAuth) -> None:
        self._auths = {auth.rp_id: auth for auth in auths}

    def verify(self, connection: Connection, bundle: str, evidence: object) -> str:
        if not isinstance(evidence, dict):
            raise ApprovalError("verification_failed", "no passkey assertion")
        raw_id = evidence.get("rawId")
        try:
            credential_id = base64url_to_bytes(raw_id) if isinstance(raw_id, str) else b""
        except ValueError:
            credential_id = b""
        rp_id = (
            connection.execute(
                select(Passkey.rp_id).where(
                    Passkey.credential_id == credential_id, Passkey.revoked_at.is_(None)
                )
            )
            .scalars()
            .first()
        )
        auth = self._auths.get(rp_id) if rp_id is not None else None
        if auth is None:
            raise ApprovalError("verification_failed", "unknown_passkey")
        return auth.verify_approval(connection, bundle, evidence)


class PasskeyApprovalVerifier:
    """The gateway's ApprovalVerifier: approvals are signed with a registered passkey."""

    def __init__(self, auth: PasskeyAuth) -> None:
        self._auth = auth

    def verify(self, connection: Connection, bundle: str, evidence: object) -> str:
        return self._auth.verify_approval(connection, bundle, evidence)


def _options(options: object) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(options_to_json(options))  # type: ignore[arg-type]
    return parsed


def system_clock() -> datetime:
    return datetime.now(UTC)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _new_id() -> str:
    return secrets.token_hex(16)


def format_code(raw: str) -> str:
    return f"{raw[:5]}-{raw[5:]}"


def normalize_code(entered: str) -> str | None:
    """Accept the code as people type it: any case, with or without the dash or spaces."""
    if len(entered) > 32:
        return None
    raw = re.sub(r"[\s-]", "", entered).upper().translate(str.maketrans("OIL", "011"))
    return raw if _CODE.fullmatch(raw) else None


def clean_label(label: str) -> str:
    label = label.strip()
    if not 1 <= len(label) <= MAX_LABEL or not label.isprintable():
        raise AuthError("invalid_label")
    return label


class PasskeyAuth:
    def __init__(
        self,
        engine: Engine,
        *,
        rp_id: str,
        origins: Sequence[str],
        rp_name: str = "Syrion",
        clock: Clock = system_clock,
    ) -> None:
        if not origins:
            raise ValueError("at least one expected origin is required")
        self._engine = engine
        self._rp_id = rp_id
        self._rp_name = rp_name
        self._origins = list(origins)
        self._clock = clock

    def _now(self) -> int:
        return int(self._clock().timestamp())

    @property
    def rp_id(self) -> str:
        return self._rp_id

    # -- enrollment (CLI) --------------------------------------------------------------------

    def create_enrollment(self) -> EnrollmentCode:
        """A new one-time code. Any earlier unused code stops working."""
        now = self._now()
        raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        enrollment_id = _new_id()
        with self._engine.begin() as connection:
            connection.execute(
                update(Enrollment).where(Enrollment.used_at.is_(None)).values(used_at=now)
            )
            connection.execute(
                insert(Enrollment).values(
                    id=enrollment_id,
                    code_hash=_sha256(raw),
                    created_at=now,
                    expires_at=now + ENROLLMENT_TTL,
                )
            )
            append_event(
                connection,
                ts=now,
                type="auth.enrollment_created",
                actor=OWNER,
                data={"enrollment": enrollment_id},
            )
        return EnrollmentCode(format_code(raw), now + ENROLLMENT_TTL)

    # -- registration ------------------------------------------------------------------------

    def begin_registration(self, entered_code: str) -> Ceremony:
        now = self._now()
        self._check_failures(now)
        raw = normalize_code(entered_code)
        enrollment = None
        if raw is not None:
            with self._engine.connect() as connection:
                enrollment = connection.execute(
                    select(Enrollment.id).where(
                        Enrollment.code_hash == _sha256(raw),
                        Enrollment.used_at.is_(None),
                        Enrollment.expires_at > now,
                    )
                ).scalar_one_or_none()
        if enrollment is None:
            self._record_failure(now, "auth.enrollment_refused", "invalid_code")
            raise AuthError("invalid_code")
        # The code is checked again, atomically, when the registration finishes.
        with self._engine.begin() as connection:
            challenge = self._new_challenge(connection, now, "registration", enrollment)
            user_handle = self._user_handle(connection)
            # Revoked ones too: a credential id can never be registered twice, so the browser
            # should say so before the ceremony rather than the runtime after it.
            existing = connection.execute(
                select(Passkey.credential_id).where(Passkey.rp_id == self._rp_id)
            ).scalars()
            options = generate_registration_options(
                rp_id=self._rp_id,
                rp_name=self._rp_name,
                user_name=OWNER,
                user_id=user_handle,
                user_display_name="Syrion owner",
                challenge=challenge[1],
                timeout=CEREMONY_TIMEOUT_MS,
                attestation=AttestationConveyancePreference.NONE,
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED,
                    user_verification=UserVerificationRequirement.REQUIRED,
                ),
                exclude_credentials=[PublicKeyCredentialDescriptor(id=c) for c in existing],
                supported_pub_key_algs=ALGORITHMS,
            )
        return Ceremony(challenge[0], _options(options))

    def finish_registration(
        self, challenge_id: str, credential: dict[str, Any], label: str
    ) -> PasskeyInfo:
        now = self._now()
        self._check_failures(now)
        try:
            label = clean_label(label)
            challenge, enrollment_id = self._consume_challenge(challenge_id, "registration", now)
            try:
                verified = verify_registration_response(
                    credential=credential,
                    expected_challenge=challenge,
                    expected_rp_id=self._rp_id,
                    expected_origin=self._origins,
                    require_user_verification=True,
                    supported_pub_key_algs=ALGORITHMS,
                )
            except (WebAuthnException, ValueError, TypeError, KeyError) as error:
                raise AuthError("verification_failed") from error
            passkey_id = _new_id()
            with self._engine.begin() as connection:
                claimed = connection.execute(
                    update(Enrollment)
                    .where(
                        Enrollment.id == enrollment_id,
                        Enrollment.used_at.is_(None),
                        Enrollment.expires_at > now,
                    )
                    .values(used_at=now)
                ).rowcount
                if claimed != 1:
                    raise AuthError("invalid_code")
                try:
                    connection.execute(
                        insert(Passkey).values(
                            id=passkey_id,
                            credential_id=verified.credential_id,
                            public_key=verified.credential_public_key,
                            sign_count=verified.sign_count,
                            rp_id=self._rp_id,
                            label=label,
                            enrollment_id=enrollment_id,
                            created_at=now,
                        )
                    )
                except IntegrityError as error:
                    raise AuthError("already_registered") from error
                append_event(
                    connection,
                    ts=now,
                    type="auth.passkey_registered",
                    actor=OWNER,
                    data={
                        "passkey": passkey_id,
                        "enrollment": enrollment_id,
                        "backed_up": verified.credential_backed_up,
                    },
                )
        except AuthError as error:
            self._record_failure(now, "auth.enrollment_refused", error.code)
            raise
        return PasskeyInfo(passkey_id, label, now, None, None)

    # -- pairing (relay RP ID, ADR-0025) ----------------------------------------------------

    def verify_paired_registration(
        self, credential: object, challenge: bytes
    ) -> PairedRegistration:
        """Check a registration made on the relay's origin over the pairing's challenge."""
        if not isinstance(credential, dict):
            raise AuthError("verification_failed")
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=self._rp_id,
                expected_origin=self._origins,
                require_user_verification=True,
                supported_pub_key_algs=RELAY_ALGORITHMS,
            )
            cose_to_pem(verified.credential_public_key)
        except (WebAuthnException, ValueError, TypeError, KeyError) as error:
            raise AuthError("verification_failed") from error
        return PairedRegistration(
            verified.credential_id,
            verified.credential_public_key,
            verified.sign_count,
            verified.credential_backed_up,
        )

    def add_paired_passkey(
        self,
        connection: Connection,
        registration: PairedRegistration,
        *,
        label: str,
        secret_hash: str,
        now: int,
    ) -> str:
        """Store a paired device's passkey on ``connection``, in the pairing's transaction.

        The pairing secret's hash takes the place of an enrollment code, already used.
        """
        enrollment_id, passkey_id = _new_id(), _new_id()
        connection.execute(
            insert(Enrollment).values(
                id=enrollment_id,
                code_hash=secret_hash,
                created_at=now,
                expires_at=now + ENROLLMENT_TTL,
                used_at=now,
            )
        )
        try:
            connection.execute(
                insert(Passkey).values(
                    id=passkey_id,
                    credential_id=registration.credential_id,
                    public_key=registration.public_key,
                    sign_count=registration.sign_count,
                    rp_id=self._rp_id,
                    label=clean_label(label),
                    enrollment_id=enrollment_id,
                    created_at=now,
                )
            )
        except IntegrityError as error:
            raise AuthError("already_registered") from error
        return passkey_id

    def user_handle(self) -> bytes:
        with self._engine.begin() as connection:
            return self._user_handle(connection)

    def relay_credentials(self) -> list[dict[str, str]]:
        """Active passkeys for this RP ID, in the form ``PUT /api/runtime/credentials`` takes."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(Passkey.id, Passkey.credential_id, Passkey.public_key)
                .where(Passkey.rp_id == self._rp_id, Passkey.revoked_at.is_(None))
                .order_by(Passkey.created_at, Passkey.id)
            ).all()
        return [
            {
                "passkey_id": row.id,
                "credential_id": bytes_to_base64url(row.credential_id),
                "public_key": cose_to_pem(row.public_key),
            }
            for row in rows
        ]

    # -- login -------------------------------------------------------------------------------

    def begin_login(self) -> Ceremony:
        now = self._now()
        self._check_failures(now)
        with self._engine.begin() as connection:
            challenge_id, challenge = self._new_challenge(connection, now, "authentication", None)
        options = generate_authentication_options(
            rp_id=self._rp_id,
            challenge=challenge,
            timeout=CEREMONY_TIMEOUT_MS,
            allow_credentials=[],  # discoverable passkeys: the authenticator offers its own
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        return Ceremony(challenge_id, _options(options))

    def finish_login(self, challenge_id: str, credential: dict[str, Any]) -> NewSession:
        now = self._now()
        self._check_failures(now)
        try:
            challenge, _ = self._consume_challenge(challenge_id, "authentication", now)
            passkey = self._find_passkey(credential)
            try:
                verified = verify_authentication_response(
                    credential=credential,
                    expected_challenge=challenge,
                    expected_rp_id=self._rp_id,
                    expected_origin=self._origins,
                    credential_public_key=passkey.public_key,
                    credential_current_sign_count=passkey.sign_count,
                    require_user_verification=True,
                )
            except (WebAuthnException, ValueError, TypeError, KeyError) as error:
                raise AuthError("verification_failed") from error
            token = secrets.token_urlsafe(32)
            with self._engine.begin() as connection:
                # Conditional on the counter we verified against, so two logins replaying the same
                # counter cannot both succeed, and on the passkey still being active.
                advanced = connection.execute(
                    update(Passkey)
                    .where(
                        Passkey.id == passkey.id,
                        Passkey.revoked_at.is_(None),
                        Passkey.sign_count == passkey.sign_count,
                    )
                    .values(sign_count=verified.new_sign_count, last_used_at=now)
                ).rowcount
                if advanced != 1:
                    raise AuthError("verification_failed")
                connection.execute(
                    insert(Session).values(
                        token_hash=_sha256(token),
                        passkey_id=passkey.id,
                        created_at=now,
                        last_seen_at=now,
                        expires_at=now + SESSION_MAX,
                    )
                )
                append_event(
                    connection,
                    ts=now,
                    type="auth.login",
                    actor=OWNER,
                    data={"passkey": passkey.id},
                )
        except AuthError as error:
            self._record_failure(now, "auth.login_failed", error.code)
            raise
        return NewSession(token, passkey.id, now + SESSION_MAX)

    # -- approvals (ADR-0004) -----------------------------------------------------------------

    def approval_options(self, bundle: str) -> dict[str, Any]:
        """Request options whose challenge is the bundle hash itself.

        Nothing is stored: the runtime rebuilds the bundle hash from its own records when the
        assertion comes back, and each item can be approved only once.
        """
        options = generate_authentication_options(
            rp_id=self._rp_id,
            challenge=bytes.fromhex(bundle),
            timeout=CEREMONY_TIMEOUT_MS,
            allow_credentials=[],
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        return _options(options)

    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str:
        """Check an assertion over ``bundle`` and advance the passkey's counter on ``connection``.

        Runs inside the gateway's approval transaction, so a refusal of any item afterwards rolls
        the counter back too. Returns the approver recorded on each approval.
        """
        if not isinstance(credential, dict):
            raise ApprovalError("verification_failed", "no passkey assertion")
        try:
            passkey = self._find_passkey(credential, connection)
        except AuthError as error:
            raise ApprovalError("verification_failed", error.code) from None
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=bytes.fromhex(bundle),
                expected_rp_id=self._rp_id,
                expected_origin=self._origins,
                credential_public_key=passkey.public_key,
                credential_current_sign_count=passkey.sign_count,
                require_user_verification=True,
            )
        except (WebAuthnException, ValueError, TypeError, KeyError) as error:
            raise ApprovalError("verification_failed", "assertion rejected") from error
        advanced = connection.execute(
            update(Passkey)
            .where(
                Passkey.id == passkey.id,
                Passkey.revoked_at.is_(None),
                Passkey.sign_count == passkey.sign_count,
            )
            .values(sign_count=verified.new_sign_count, last_used_at=self._now())
        ).rowcount
        if advanced != 1:
            raise ApprovalError("verification_failed", "passkey changed during approval")
        return f"passkey:{passkey.id}"

    # -- sessions ----------------------------------------------------------------------------

    def authenticate(self, token: str | None) -> SessionInfo | None:
        """The session behind a cookie, or None. Ends sessions that ran out."""
        if not token or len(token) > MAX_TOKEN:
            return None
        now = self._now()
        token_hash = _sha256(token)
        with self._engine.begin() as connection:
            session = connection.execute(
                select(
                    Session.passkey_id,
                    Session.created_at,
                    Session.last_seen_at,
                    Session.expires_at,
                    Passkey.label,
                )
                .join(Passkey, Passkey.id == Session.passkey_id)
                .where(Session.token_hash == token_hash, Session.ended_at.is_(None))
            ).first()
            if session is None:
                return None
            reason = (
                "expired"
                if now >= session.expires_at
                else "idle"
                if now - session.last_seen_at >= SESSION_IDLE
                else None
            )
            if reason is not None:
                self._end_session(connection, now, token_hash, session.passkey_id, reason)
                return None
            last_seen = session.last_seen_at
            if now - last_seen >= TOUCH_INTERVAL:
                connection.execute(
                    update(Session)
                    .where(Session.token_hash == token_hash, Session.ended_at.is_(None))
                    .values(last_seen_at=now)
                )
                last_seen = now
            return SessionInfo(
                passkey_id=session.passkey_id,
                passkey_label=session.label,
                created_at=session.created_at,
                expires_at=session.expires_at,
                idle_expires_at=min(session.expires_at, last_seen + SESSION_IDLE),
            )

    def logout(self, token: str | None) -> None:
        if not token or len(token) > MAX_TOKEN:
            return
        now = self._now()
        token_hash = _sha256(token)
        with self._engine.begin() as connection:
            passkey_id = connection.execute(
                select(Session.passkey_id).where(
                    Session.token_hash == token_hash, Session.ended_at.is_(None)
                )
            ).scalar_one_or_none()
            if passkey_id is not None:
                self._end_session(connection, now, token_hash, passkey_id, "logout")

    # -- passkeys ----------------------------------------------------------------------------

    def list_passkeys(self) -> list[PasskeyInfo]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    Passkey.id,
                    Passkey.label,
                    Passkey.created_at,
                    Passkey.last_used_at,
                    Passkey.revoked_at,
                )
                # Only this RP ID's: a paired phone's passkey is managed with its device.
                .where(Passkey.rp_id == self._rp_id)
                .order_by(Passkey.created_at, Passkey.id)
            )
            return [PasskeyInfo(*row) for row in rows]

    def revoke_passkey(self, passkey_id: str, *, keep_one: bool) -> int:
        """Revoke a passkey and end its sessions. Returns the number of sessions ended.

        ``keep_one`` (the dashboard) refuses to revoke the last active passkey; the CLI may.
        """
        if not _HEX32.fullmatch(passkey_id):
            raise AuthError("not_found")
        now = self._now()
        with self._engine.begin() as connection:
            if keep_one:
                others = connection.execute(
                    select(func.count())
                    .select_from(Passkey)
                    .where(
                        Passkey.revoked_at.is_(None),
                        Passkey.id != passkey_id,
                        Passkey.rp_id == self._rp_id,
                    )
                ).scalar_one()
                if others == 0:
                    raise AuthError("last_passkey")
            revoked = connection.execute(
                update(Passkey)
                .where(
                    Passkey.id == passkey_id,
                    Passkey.revoked_at.is_(None),
                    Passkey.rp_id == self._rp_id,
                )
                .values(revoked_at=now)
            ).rowcount
            if revoked != 1:
                raise AuthError("not_found")
            ended = connection.execute(
                update(Session)
                .where(Session.passkey_id == passkey_id, Session.ended_at.is_(None))
                .values(ended_at=now, end_reason="revoked")
            ).rowcount
            append_event(
                connection,
                ts=now,
                type="auth.passkey_revoked",
                actor=OWNER,
                data={"passkey": passkey_id, "sessions_ended": ended},
            )
        return ended

    # -- internals ---------------------------------------------------------------------------

    def _check_failures(self, now: int) -> None:
        with self._engine.connect() as connection:
            recent = connection.execute(
                select(func.count())
                .select_from(AuditEvent)
                .where(AuditEvent.type.in_(FAILURE_EVENTS), AuditEvent.ts > now - FAILURE_WINDOW)
            ).scalar_one()
        if recent >= MAX_FAILURES:
            raise AuthError("rate_limited")

    def _new_challenge(
        self, connection: Connection, now: int, purpose: str, enrollment_id: str | None
    ) -> tuple[str, bytes]:
        # Expired challenges are useless; keep the table small.
        connection.execute(delete(AuthChallenge).where(AuthChallenge.expires_at < now - 3600))
        recent = connection.execute(
            select(func.count())
            .select_from(AuthChallenge)
            .where(AuthChallenge.created_at > now - CHALLENGE_WINDOW)
        ).scalar_one()
        if recent >= MAX_CHALLENGES:
            raise AuthError("rate_limited")
        challenge_id, challenge = _new_id(), secrets.token_bytes(32)
        connection.execute(
            insert(AuthChallenge).values(
                id=challenge_id,
                purpose=purpose,
                challenge=challenge,
                enrollment_id=enrollment_id,
                created_at=now,
                expires_at=now + CHALLENGE_TTL,
            )
        )
        return challenge_id, challenge

    def _consume_challenge(self, challenge_id: str, purpose: str, now: int) -> tuple[bytes, str]:
        """Mark a challenge used, in its own transaction: a failed attempt still burns it."""
        if not isinstance(challenge_id, str) or not _HEX32.fullmatch(challenge_id):
            raise AuthError("invalid_challenge")
        with self._engine.begin() as connection:
            row = connection.execute(
                update(AuthChallenge)
                .where(
                    AuthChallenge.id == challenge_id,
                    AuthChallenge.purpose == purpose,
                    AuthChallenge.used_at.is_(None),
                    AuthChallenge.expires_at > now,
                )
                .values(used_at=now)
                .returning(AuthChallenge.challenge, AuthChallenge.enrollment_id)
            ).first()
        if row is None:
            raise AuthError("invalid_challenge")
        return row.challenge, row.enrollment_id or ""

    def _find_passkey(
        self, credential: dict[str, Any], connection: Connection | None = None
    ) -> _StoredPasskey:
        raw_id = credential.get("rawId") if isinstance(credential, dict) else None
        if not isinstance(raw_id, str) or len(raw_id) > 1400:
            raise AuthError("verification_failed")
        try:
            credential_id = base64url_to_bytes(raw_id)
        except ValueError as error:
            raise AuthError("verification_failed") from error
        query = select(Passkey.id, Passkey.public_key, Passkey.sign_count).where(
            Passkey.credential_id == credential_id,
            Passkey.rp_id == self._rp_id,
            Passkey.revoked_at.is_(None),
        )
        if connection is not None:
            row = connection.execute(query).first()
        else:
            with self._engine.connect() as own:
                row = own.execute(query).first()
        if row is None:
            raise AuthError("unknown_passkey")
        return _StoredPasskey(row.id, row.public_key, row.sign_count)

    def _user_handle(self, connection: Connection) -> bytes:
        """One stable WebAuthn user handle for the owner, created on first enrollment."""
        stored = connection.execute(
            select(RuntimeMeta.value).where(RuntimeMeta.key == USER_HANDLE_KEY)
        ).scalar_one_or_none()
        if stored is not None:
            return bytes.fromhex(stored)
        handle = secrets.token_bytes(32)
        connection.execute(insert(RuntimeMeta).values(key=USER_HANDLE_KEY, value=handle.hex()))
        return handle

    @staticmethod
    def _end_session(
        connection: Connection, now: int, token_hash: str, passkey_id: str, reason: str
    ) -> None:
        ended = connection.execute(
            update(Session)
            .where(Session.token_hash == token_hash, Session.ended_at.is_(None))
            .values(ended_at=now, end_reason=reason)
        ).rowcount
        if ended == 1:
            append_event(
                connection,
                ts=now,
                type="auth.logout" if reason == "logout" else "auth.session_ended",
                actor=OWNER if reason == "logout" else RUNTIME,
                data={"passkey": passkey_id, "reason": reason},
            )

    @staticmethod
    def _failure(connection: Connection, now: int, event: str, code: str) -> None:
        append_event(connection, ts=now, type=event, actor=UNKNOWN_CLIENT, data={"code": code})

    def _record_failure(self, now: int, event: str, code: str) -> None:
        if code == "rate_limited":
            return  # not counted again, so a flood cannot keep extending the pause
        with self._engine.begin() as connection:
            self._failure(connection, now, event, code)
