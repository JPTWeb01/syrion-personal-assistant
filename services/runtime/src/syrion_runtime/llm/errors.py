"""Normalized model errors. Every provider failure becomes one of these codes, with a short message
the owner can read. No error ever leads to another provider being tried (ADR-0009)."""

from __future__ import annotations

from typing import Literal

ErrorCode = Literal[
    "unknown_model",  # not in the registry
    "model_missing",  # in the registry, but not installed in the provider
    "capability_missing",  # e.g. tools asked of a model that cannot call them
    "context_too_long",  # the request does not fit the model's context window
    "insufficient_resources",  # not enough free VRAM or RAM to load the model (ADR-0019)
    "unavailable",  # the provider cannot be reached
    "timeout",
    "circuit_open",  # too many recent failures; waiting before trying again
    "provider_error",  # the provider answered with an error
    "bad_response",  # the provider's answer could not be understood
    "stopped",  # the emergency stop is on
    "cancelled",  # the caller stopped reading
    # Cloud providers (ADR-0021)
    "approval_required",  # sending to a cloud model needs the owner's approval for this request
    "not_configured",  # no API key is set for the provider
    "auth_failed",  # the provider refused the API key
    "rate_limited",  # the provider's free limit is used up; it says when to try again
]

# Worth trying again, on the same provider and model, before any output was produced.
RETRYABLE: frozenset[str] = frozenset({"unavailable", "timeout", "provider_error"})


class LLMError(Exception):
    def __init__(self, code: ErrorCode, detail: str = "", *, retryable: bool | None = None) -> None:
        self.code: ErrorCode = code
        self.detail = detail[:500]
        self.retryable = code in RETRYABLE if retryable is None else retryable
        super().__init__(f"{code}: {self.detail}" if self.detail else code)
