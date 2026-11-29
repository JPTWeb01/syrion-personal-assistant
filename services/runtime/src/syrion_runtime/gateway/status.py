"""Approval lifecycle (SECURITY §3.2).

    proposed ─► pending ─► approved ─► consumed ─► executed | failed
                  ├─► denied   ├─► expired
                  └─► cancelled

"proposed" is the moment of validation inside PermissionGateway.propose; a proposal that fails
validation is never stored, so rows start at "pending". The same transition table is enforced by a
database trigger (migration 0002), so a bug or a direct SQL write cannot skip a step.
"""

from __future__ import annotations

from enum import StrEnum


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    CONSUMED = "consumed"
    EXECUTED = "executed"
    FAILED = "failed"


TRANSITIONS: dict[ApprovalStatus, frozenset[ApprovalStatus]] = {
    ApprovalStatus.PENDING: frozenset(
        {
            ApprovalStatus.APPROVED,
            ApprovalStatus.DENIED,
            ApprovalStatus.EXPIRED,
            ApprovalStatus.CANCELLED,
        }
    ),
    ApprovalStatus.APPROVED: frozenset(
        {ApprovalStatus.CONSUMED, ApprovalStatus.EXPIRED, ApprovalStatus.CANCELLED}
    ),
    ApprovalStatus.CONSUMED: frozenset({ApprovalStatus.EXECUTED, ApprovalStatus.FAILED}),
    ApprovalStatus.DENIED: frozenset(),
    ApprovalStatus.EXPIRED: frozenset(),
    ApprovalStatus.CANCELLED: frozenset(),
    ApprovalStatus.EXECUTED: frozenset(),
    ApprovalStatus.FAILED: frozenset(),
}

TERMINAL = frozenset(status for status, targets in TRANSITIONS.items() if not targets)


def can_transition(current: ApprovalStatus, new: ApprovalStatus) -> bool:
    return new in TRANSITIONS[current]


def allowed_pairs() -> list[tuple[str, str]]:
    """Every legal (old, new) pair, sorted; used to build the database trigger."""
    return sorted((old.value, new.value) for old, targets in TRANSITIONS.items() for new in targets)
