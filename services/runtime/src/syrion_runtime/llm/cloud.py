"""What the cloud adapters share (ADR-0021): the API key from Credential Manager, health without a
network call, and error details that never repeat what the provider said.

A provider's error message can quote the request back, so only the HTTP status and the provider's
error code (a fixed identifier such as ``rate_limit_exceeded``) reach the owner or the logs.
"""

from __future__ import annotations

import re

from syrion_runtime.credentials import ApiKey, KeyStore, KeyStoreError
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.ollama import ProviderHealth

TIMEOUT_S = 60.0
_CODE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def safe_code(value: object) -> str:
    """A provider's error code if it is a plain identifier, else nothing."""
    return value if isinstance(value, str) and _CODE.fullmatch(value) else ""


def retry_after(value: object) -> int | None:
    """Whole seconds from a Retry-After header, if it is a plain number of seconds."""
    try:
        seconds = float(str(value))
    except ValueError:
        return None
    return max(0, round(seconds)) if 0 <= seconds < 7 * 86_400 else None


def rate_limited(label: str, seconds: int | None, *, resets: str) -> LLMError:
    when = f"try again in about {seconds} s" if seconds is not None else resets
    return LLMError(
        "rate_limited",
        f"{label}'s free limit is used up; {when}. Choose the local model or another provider, "
        "or wait.",
        retryable=False,
    )


class CloudProvider:
    """The parts of a cloud adapter that don't depend on the SDK."""

    name: str
    label: str
    models: frozenset[str]

    def __init__(self, keys: KeyStore, *, timeout_s: float = TIMEOUT_S) -> None:
        self._keys = keys
        self._timeout = timeout_s

    def _key(self) -> ApiKey | None:
        try:
            return self._keys.get(self.name)
        except KeyStoreError:
            return None

    def require_key(self) -> ApiKey:
        try:
            key = self._keys.get(self.name)
        except KeyStoreError as error:
            raise LLMError("not_configured", str(error), retryable=False) from None
        if key is None:
            raise LLMError(
                "not_configured",
                f"no {self.label} API key is set; run `syrion keys set {self.name}` at the PC",
                retryable=False,
            )
        return key

    def health(self) -> ProviderHealth:
        """Whether a key is set. Nothing is sent: asking the provider would spend free quota."""
        if self._key() is None:
            return ProviderHealth(ok=False, detail=f"no API key (syrion keys set {self.name})")
        return ProviderHealth(ok=True, detail="API key set")

    def installed(self) -> set[str]:
        """The registered models this provider can serve now: all of them once a key is set."""
        return set(self.models) if self._key() is not None else set()

    def close(self) -> None:
        """Clients are made per request, so there is nothing to close."""
