"""Hash-chained audit log (SECURITY §10)."""

from syrion_runtime.audit.chain import (
    GENESIS_HASH,
    AuditError,
    Event,
    VerifyResult,
    append_event,
    iter_events,
    verify_chain,
)

__all__ = [
    "GENESIS_HASH",
    "AuditError",
    "Event",
    "VerifyResult",
    "append_event",
    "iter_events",
    "verify_chain",
]
