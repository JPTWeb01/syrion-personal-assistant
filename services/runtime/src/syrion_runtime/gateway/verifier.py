"""Who may approve. The gateway asks a verifier to check evidence bound to a bundle hash.

The evidence is a passkey assertion whose WebAuthn challenge is the bundle hash of the selected
operations (ADR-0004, ADR-0006): ``canonical.bundle_hash``, which carries its own type label, so it
never equals an operation hash or a login challenge. A single approval is a bundle of one.

The verifier runs inside the transaction that approves the bundle, on the same connection, so any
state it changes (a passkey's signature counter) commits or rolls back with the approvals.
Without a configured verifier the runtime uses RejectAllVerifier, so nothing can be approved.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy import Connection

from syrion_runtime.gateway.errors import ApprovalError


class ApprovalVerifier(Protocol):
    def verify(self, connection: Connection, bundle: str, evidence: object) -> str:
        """Return an identifier for the approver, or raise ApprovalError("verification_failed")."""
        ...


class RejectAllVerifier:
    """Deny by default: no evidence is ever good enough."""

    def verify(self, connection: Connection, bundle: str, evidence: object) -> str:
        raise ApprovalError("verification_failed", "no approval method is configured")
