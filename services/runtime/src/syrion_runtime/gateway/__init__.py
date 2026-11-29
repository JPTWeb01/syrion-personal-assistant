"""Permission Gateway (SECURITY §3). Agents submit OperationProposals here and nowhere else."""

from syrion_runtime.gateway.canonical import CanonicalError, bundle_hash
from syrion_runtime.gateway.errors import ApprovalError, GatewayError, ProposalError
from syrion_runtime.gateway.operation import (
    OperationProposal,
    OperationRequest,
    Provenance,
    RiskTier,
)
from syrion_runtime.gateway.service import ApprovalRecord, PendingApproval, PermissionGateway
from syrion_runtime.gateway.status import ApprovalStatus
from syrion_runtime.gateway.tools import ToolRegistry, ToolSpec
from syrion_runtime.gateway.verifier import ApprovalVerifier, RejectAllVerifier

__all__ = [
    "ApprovalError",
    "ApprovalRecord",
    "ApprovalStatus",
    "ApprovalVerifier",
    "CanonicalError",
    "GatewayError",
    "OperationProposal",
    "OperationRequest",
    "PendingApproval",
    "PermissionGateway",
    "ProposalError",
    "Provenance",
    "RejectAllVerifier",
    "RiskTier",
    "ToolRegistry",
    "ToolSpec",
    "bundle_hash",
]
