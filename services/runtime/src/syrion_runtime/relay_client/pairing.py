"""Pairing a device through the relay (ADR-0025).

1. ``start`` makes a one-time secret. The dashboard shows it as a QR code for
   ``https://<relay>/pair#<secret>.<user handle>``; the fragment never reaches a server.
2. The phone posts a request sealed with the secret: its X25519 public key, a passkey registered
   for the relay's RP ID over a challenge bound to that key, and a label. ``sync`` (called by the
   relay client on each poll) checks it and answers with the runtime's public key.
3. Both sides derive a six-digit code. The owner types the phone's code on this PC and confirms
   with a local passkey (``confirm``). One attempt: a wrong code refuses the pairing.
4. Only then are the device and its passkey stored, in one transaction with an audit event, and
   the envelope keys put in Credential Manager. The phone is told ``paired``.

At most one pairing is pending, and only in memory: a restart forgets it. Nothing about it is
logged except its outcome.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from sqlalchemy import Engine, insert

from syrion_runtime.audit.chain import append_event
from syrion_runtime.auth.service import (
    OWNER,
    AuthError,
    PairedRegistration,
    PasskeyAuth,
    clean_label,
)
from syrion_runtime.credentials import Secret, SecretStore
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.crypto import CryptoError, PairingSecret
from syrion_runtime.storage.models import RelayDevice

PAIRING_TTL = 10 * 60  # the same as the relay keeps a pairing
MAX_LABEL = 64

State = Literal["waiting", "confirm", "paired", "refused"]


class PairingError(Exception):
    """A refused pairing step. ``code`` is safe to show and to log."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def device_secret_name(device: str) -> str:
    return f"relay-device-{device}"


@dataclass(frozen=True, slots=True)
class PutReply:
    pair_id: str
    reply: str


@dataclass(frozen=True, slots=True)
class DeletePairing:
    pair_id: str


Action = PutReply | DeletePairing


@dataclass(slots=True)
class _Pending:
    secret: PairingSecret
    started_at: int
    state: State = "waiting"
    device_public: bytes = b""
    runtime_public: bytes = b""
    keys: crypto.EnvelopeKeys | None = None
    registration: PairedRegistration | None = None
    label: str = ""
    reply: str | None = None
    delivered: str | None = None
    reason: str | None = None

    @property
    def device(self) -> str:
        return crypto.device_id(self.device_public)


@dataclass(frozen=True, slots=True)
class PairingStatus:
    state: State | None
    url: str | None
    expires_at: int | None
    label: str | None
    device: str | None
    reason: str | None


@dataclass(frozen=True, slots=True)
class Paired:
    device: str
    passkey_id: str
    label: str


class PairingService:
    def __init__(
        self,
        engine: Engine,
        *,
        local: PasskeyAuth,
        remote: PasskeyAuth,
        relay_origin: str,
        secrets: SecretStore,
        clock: Callable[[], datetime],
        on_paired: Callable[[], None] = lambda: None,
    ) -> None:
        self._engine = engine
        self._local = local
        self._remote = remote
        self._origin = relay_origin.rstrip("/")
        self._secrets = secrets
        self._clock = clock
        self._on_paired = on_paired
        self._lock = threading.Lock()
        self._pending: _Pending | None = None

    def _now(self) -> int:
        return int(self._clock().timestamp())

    def _live(self, now: int) -> _Pending | None:
        pending = self._pending
        if pending is not None and now >= pending.started_at + PAIRING_TTL:
            self._pending = pending = None
        return pending

    # -- the dashboard ---------------------------------------------------------------------

    def start(self) -> PairingStatus:
        """Begin a new pairing, replacing any pending one."""
        with self._lock:
            now = self._now()
            self._pending = _Pending(PairingSecret.new(), now)
            return self._status(now)

    def status(self) -> PairingStatus:
        with self._lock:
            return self._status(self._now())

    def _status(self, now: int) -> PairingStatus:
        pending = self._live(now)
        if pending is None:
            return PairingStatus(None, None, None, None, None, None)
        handle = self._remote.user_handle()
        fragment = f"{crypto.b64url(pending.secret.raw)}.{crypto.b64url(handle)}"
        waiting = pending.state == "waiting"
        return PairingStatus(
            state=pending.state,
            url=f"{self._origin}/pair#{fragment}" if waiting else None,
            expires_at=pending.started_at + PAIRING_TTL,
            label=pending.label or None,
            device=pending.device if pending.device_public else None,
            reason=pending.reason,
        )

    def confirm_options(self) -> dict[str, Any]:
        """WebAuthn request options for the local passkey that confirms the pairing."""
        with self._lock:
            pending = self._require("confirm")
            return self._local.approval_options(
                pending.secret.confirm_challenge(pending.device_public, pending.runtime_public)
            )

    def confirm(self, code: str, credential: object, *, actor: str = OWNER) -> Paired:
        """The owner typed ``code`` from the phone and signed with a local passkey."""
        with self._lock:
            pending = self._require("confirm")
            now = self._now()
            expected = pending.secret.code(pending.device_public, pending.runtime_public)
            if not isinstance(code, str) or not hmac.compare_digest(
                code.strip().encode(), expected.encode()
            ):
                self._refuse(pending, now, "code_mismatch", actor)
                raise PairingError("code_mismatch")
            if pending.keys is None or pending.registration is None:
                raise PairingError("wrong_state")
            registration = pending.registration
            device = pending.device
            name = device_secret_name(device)
            self._secrets.set(name, Secret(pending.keys.to_bytes()))
            try:
                with self._engine.begin() as connection:
                    challenge = pending.secret.confirm_challenge(
                        pending.device_public, pending.runtime_public
                    )
                    try:
                        approver = self._local.verify_approval(connection, challenge, credential)
                    except ApprovalError as error:
                        raise PairingError("verification_failed") from error
                    try:
                        passkey_id = self._remote.add_paired_passkey(
                            connection,
                            registration,
                            label=pending.label,
                            secret_hash=hashlib.sha256(
                                pending.secret.raw.hex().encode()
                            ).hexdigest(),
                            now=now,
                        )
                    except AuthError as error:
                        raise PairingError(error.code) from error
                    connection.execute(
                        insert(RelayDevice).values(
                            id=device,
                            label=pending.label,
                            public_key=pending.device_public,
                            passkey_id=passkey_id,
                            created_at=now,
                            in_seq=0,
                            out_seq=0,
                            status_seq=0,
                        )
                    )
                    append_event(
                        connection,
                        ts=now,
                        type="relay.device_paired",
                        actor=approver if actor == OWNER else actor,
                        data={"device": device, "passkey": passkey_id, "label": pending.label},
                    )
            except BaseException:
                self._secrets.remove(name)
                raise
            pending.state = "paired"
            pending.reply = pending.secret.seal("reply", {"v": 1, "stage": "paired"})
            pending.keys = None
        self._on_paired()
        return Paired(device, passkey_id, pending.label)

    def cancel(self, *, actor: str = OWNER) -> None:
        with self._lock:
            now = self._now()
            pending = self._live(now)
            if pending is None or pending.state in ("paired", "refused"):
                self._pending = None
                return
            self._refuse(pending, now, "cancelled", actor)

    def _require(self, state: State) -> _Pending:
        pending = self._live(self._now())
        if pending is None:
            raise PairingError("no_pairing")
        if pending.state != state:
            raise PairingError("wrong_state")
        return pending

    def _refuse(self, pending: _Pending, now: int, reason: str, actor: str) -> None:
        pending.state = "refused"
        pending.reason = reason
        pending.keys = None
        pending.registration = None
        pending.reply = pending.secret.seal("reply", {"v": 1, "stage": "refused"})
        with self._engine.begin() as connection:
            append_event(
                connection,
                ts=now,
                type="relay.pair_refused",
                actor=actor,
                data={"reason": reason},
            )

    # -- the relay client --------------------------------------------------------------------

    def sync(self, pairings: list[dict[str, Any]]) -> list[Action]:
        """What to do with the pairings the relay holds: answer ours, delete everyone else's."""
        actions: list[Action] = []
        with self._lock:
            now = self._now()
            pending = self._live(now)
            for item in pairings:
                pair_id = item.get("id")
                if not isinstance(pair_id, str):
                    continue
                if pending is None or pair_id != pending.secret.pair_id:
                    actions.append(DeletePairing(pair_id))
                    continue
                if pending.state == "waiting":
                    self._take_request(pending, item.get("request"), now)
                if pending.reply is not None and pending.reply != pending.delivered:
                    actions.append(PutReply(pair_id, pending.reply))
        return actions

    def delivered(self, action: PutReply) -> None:
        with self._lock:
            pending = self._pending
            if pending is not None and pending.secret.pair_id == action.pair_id:
                pending.delivered = action.reply

    def _take_request(self, pending: _Pending, blob: object, now: int) -> None:
        try:
            request = pending.secret.open("request", blob)
            device_public = crypto.b64url_decode(request.get("device_pub"), max_chars=43)
            label = request.get("label")
            if (
                set(request) != {"v", "device_pub", "credential", "label"}
                or request["v"] != 1
                or len(device_public) != 32
                or not isinstance(label, str)
                or not 1 <= len(label) <= MAX_LABEL
            ):
                raise CryptoError("bad_message")
            label = clean_label(label)
            registration = self._remote.verify_paired_registration(
                request["credential"], pending.secret.registration_challenge(device_public)
            )
            private = X25519PrivateKey.generate()
            runtime_public = private.public_key().public_bytes_raw()
            device = crypto.device_id(device_public)
            keys = crypto.derive_keys(
                private, device_public, secret=pending.secret.raw, device=device
            )
        except (CryptoError, AuthError) as error:
            code = error.code
            self._refuse(pending, now, f"bad_request:{code}", OWNER)
            return
        # The runtime's private key ends here; only the derived keys are kept.
        pending.device_public = device_public
        pending.runtime_public = runtime_public
        pending.keys = keys
        pending.registration = registration
        pending.label = label
        pending.state = "confirm"
        pending.reply = pending.secret.seal(
            "reply",
            {
                "v": 1,
                "stage": "key",
                "runtime_pub": crypto.b64url(runtime_public),
                "device": device,
            },
        )
