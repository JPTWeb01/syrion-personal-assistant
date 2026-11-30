"""Passkey login and dashboard sessions."""

from syrion_runtime.auth.service import (
    AuthError,
    Ceremony,
    EnrollmentCode,
    MultiRPApprovalVerifier,
    NewSession,
    PairedRegistration,
    PasskeyApprovalVerifier,
    PasskeyAuth,
    PasskeyInfo,
    SessionInfo,
)

__all__ = [
    "AuthError",
    "Ceremony",
    "EnrollmentCode",
    "MultiRPApprovalVerifier",
    "NewSession",
    "PairedRegistration",
    "PasskeyApprovalVerifier",
    "PasskeyAuth",
    "PasskeyInfo",
    "SessionInfo",
]
