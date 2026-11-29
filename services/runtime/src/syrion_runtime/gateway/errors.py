"""Gateway errors. Each carries a stable machine-readable code for tests, the audit log and UI."""

from __future__ import annotations

from typing import Literal

ProposalCode = Literal[
    "invalid_request",
    "unknown_tool",
    "invalid_params",
    "too_large",
    "duplicate",
]

ApprovalCode = Literal[
    "not_found",
    "hash_mismatch",
    "agent_mismatch",
    "expired",
    "invalid_state",
    "verification_failed",
    "integrity_error",
    "invalid_bundle",
    "mixed_agents",
    "high_risk_bundled",
]


class GatewayError(Exception):
    """Base class for every refusal the Permission Gateway makes."""

    code: str

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class ProposalError(GatewayError):
    """The proposal never became a pending approval."""

    def __init__(self, code: ProposalCode, detail: str = "") -> None:
        super().__init__(code, detail)


class ApprovalError(GatewayError):
    """An approve, deny, cancel, consume or finish step was refused."""

    def __init__(self, code: ApprovalCode, detail: str = "") -> None:
        super().__init__(code, detail)
