"""The LLM router: the only code that talks to a model provider (ARCHITECTURE §7, ADR-0018).

For every request it checks the model can do what is asked, honours the emergency stop, asks the
resource guard whether the PC has room to load the model (ADR-0019), honours the provider's circuit
breaker, retries a few times on the same provider and model when nothing has
been produced yet, and records usage. It never sends a request to a different provider or model
than the one checked (ADR-0009): a failure is reported to the caller, who decides what to do.

A cloud model (ADR-0021) also needs the owner's approval for that exact request. The router asks
its cloud gate, and without a gate every cloud request is refused with ``approval_required``. A
cloud request is never retried, because each try sends the data again.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Protocol

from syrion_runtime.llm.breaker import CircuitBreaker
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.ollama import ProviderHealth
from syrion_runtime.llm.registry import ModelRegistry, ModelSpec
from syrion_runtime.llm.types import ChatRequest, ChatResult, Chunk, ToolCall, Usage
from syrion_runtime.llm.usage import UsageLog

# Errors that say something about the provider's health, so they count towards its breaker.
_PROVIDER_FAULTS = frozenset({"unavailable", "timeout", "provider_error", "bad_response"})


# Checks that a cloud request was approved, given the approval the caller names; raises LLMError.
CloudGate = Callable[[ModelSpec, ChatRequest, str | None], None]


class Provider(Protocol):
    name: str

    def health(self) -> ProviderHealth: ...

    def installed(self) -> set[str]: ...

    def stream(self, spec: ModelSpec, request: ChatRequest) -> Iterator[Chunk]: ...


@dataclass(frozen=True, slots=True)
class ModelStatus:
    spec: ModelSpec
    installed: bool | None  # None: the provider could not be asked
    default: bool


class LLMRouter:
    def __init__(
        self,
        registry: ModelRegistry,
        providers: Mapping[str, Provider],
        *,
        usage: UsageLog | None = None,
        stopped: Callable[[], bool] = lambda: False,
        guard: Callable[[ModelSpec], None] | None = None,
        cloud_gate: CloudGate | None = None,
        retries: int = 2,
        backoff_s: float = 0.5,
        breaker: Callable[[], CircuitBreaker] = CircuitBreaker,
        stop_check_s: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.registry = registry
        self._providers = dict(providers)
        self._usage = usage
        self._stopped = stopped
        self._guard = guard
        self._cloud_gate = cloud_gate
        self._retries = retries
        self._backoff = backoff_s
        self._breakers = {name: breaker() for name in self._providers}
        self._stop_check = stop_check_s
        self._sleep = sleep
        self._clock = clock

    # -- status -----------------------------------------------------------------------------------

    def health(self) -> dict[str, ProviderHealth]:
        return {name: provider.health() for name, provider in self._providers.items()}

    def provider_health(self, provider: str) -> ProviderHealth:
        """One provider's health, e.g. whether a cloud provider has its API key."""
        found = self._providers.get(provider)
        if found is None:
            return ProviderHealth(False, None, f"the {provider} provider is not configured")
        return found.health()

    def breaker_state(self, provider: str) -> str:
        return self._breakers[provider].state

    def models(self) -> list[ModelStatus]:
        installed: dict[str, set[str] | None] = {}
        for name, provider in self._providers.items():
            try:
                installed[name] = provider.installed()
            except LLMError:
                installed[name] = None
        out = []
        for spec in self.registry.all():
            found = installed.get(spec.provider)
            out.append(
                ModelStatus(
                    spec,
                    None if found is None else spec.name in found,
                    spec.name == self.registry.default,
                )
            )
        return out

    # -- requests ---------------------------------------------------------------------------------

    def stream(self, request: ChatRequest, *, approval: str | None = None) -> Iterator[Chunk]:
        """The reply chunk by chunk. Raises LLMError; closing the iterator cancels the request.

        ``approval`` names the owner's approval for a cloud request; local models ignore it.
        """
        spec = self.registry.check(request)
        provider = self._providers.get(spec.provider)
        if provider is None:
            raise LLMError("unavailable", f"the {spec.provider} provider is not configured")
        if self._stopped():
            raise LLMError("stopped", "the emergency stop is on; resume it in the dashboard")
        if spec.cloud:
            if self._cloud_gate is None:
                raise LLMError(
                    "approval_required",
                    f"sending to {spec.provider} needs your approval for this message, given in "
                    "the dashboard chat",
                )
            self._cloud_gate(spec, request, approval)
        if self._guard is not None:  # raises insufficient_resources; never picks another model
            self._guard(spec)
        return self._run(spec, provider, request)

    def chat(self, request: ChatRequest, *, approval: str | None = None) -> ChatResult:
        content: list[str] = []
        thinking: list[str] = []
        calls: list[ToolCall] = []
        last = Chunk()
        for chunk in self.stream(request, approval=approval):
            content.append(chunk.content)
            thinking.append(chunk.thinking)
            calls.extend(chunk.tool_calls)
            last = chunk
        spec = self.registry.get(request.model)
        return ChatResult(
            model=spec.name,
            provider=spec.provider,
            content="".join(content),
            thinking="".join(thinking),
            tool_calls=tuple(calls),
            done_reason=last.done_reason,
            usage=last.usage or Usage(),
        )

    def _run(self, spec: ModelSpec, provider: Provider, request: ChatRequest) -> Iterator[Chunk]:
        breaker = self._breakers[spec.provider]
        started_at = self._usage.now() if self._usage else 0
        started = self._clock()

        def record(outcome: str, code: str | None = None, usage: Usage | None = None) -> None:
            if self._usage is not None:
                elapsed = int((self._clock() - started) * 1000)
                self._usage.record(
                    at=started_at,
                    provider=spec.provider,
                    model=spec.name,
                    outcome=outcome,
                    error_code=code,
                    usage=usage,
                    duration_ms=elapsed,
                )

        attempt = 0
        retries = 0 if spec.cloud else self._retries  # a retry would send the data again
        while True:
            if not breaker.allow():
                error = LLMError(
                    "circuit_open",
                    f"{spec.provider} failed several times; trying again in "
                    f"{breaker.retry_in():.0f} s",
                )
                record("error", error.code)
                raise error
            produced = False
            usage: Usage | None = None
            chunks = provider.stream(spec, request)
            next_check = self._clock() + self._stop_check
            try:
                for chunk in chunks:
                    if self._clock() >= next_check:
                        if self._stopped():
                            raise LLMError("stopped", "the emergency stop cut this reply off")
                        next_check = self._clock() + self._stop_check
                    produced = True
                    if chunk.done:
                        usage = chunk.usage
                    yield chunk
            except GeneratorExit:  # the caller stopped reading
                breaker.release()
                record("cancelled", usage=usage)
                raise
            except LLMError as error:
                if error.code in _PROVIDER_FAULTS:
                    breaker.failure()
                else:
                    breaker.release()
                if error.retryable and not produced and attempt < retries:
                    self._sleep(self._backoff * 2**attempt)
                    attempt += 1
                    continue
                record("error", error.code)
                raise
            finally:
                close = getattr(chunks, "close", None)
                if close is not None:
                    close()
            breaker.success()
            record("ok", usage=usage)
            return
