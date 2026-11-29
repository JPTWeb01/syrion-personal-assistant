"""Who may approve. The gateway asks a verifier to check evidence bound to the operation hash.

Phase 2c adds a WebAuthn verifier: the evidence is a passkey assertion whose challenge is the
operation hash (ADR-0004). Until then the runtime uses RejectAllVerifier, so nothing can be
approved outside the test suite.
"""

from __future__ import annotations

from typing import Protocol

from syrion_runtime.gateway.errors import ApprovalError


class ApprovalVerifier(Protocol):
    def verify(self, operation_hash: str, evidence: object) -> str:
        """Return an identifier for the approver, or raise ApprovalError("verification_failed")."""
        ...


class RejectAllVerifier:
    """Deny by default: no evidence is ever good enough."""

    def verify(self, operation_hash: str, evidence: object) -> str:
        raise ApprovalError("verification_failed", "no approval method is configured")
