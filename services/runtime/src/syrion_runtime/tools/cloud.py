"""cloud.chat: sending one chat request to Groq or Gemini (SECURITY §5, ADR-0022).

Each cloud request is its own R2 operation. Its parameters are everything that leaves the PC: the
provider, the model, every message in full, the reply limit, how the owner classified the content
and the paid-tier cost estimate. The owner approves that exact operation with a passkey, the
gateway consumes it once, and only then does this tool ask the LLM router to send it.

The router checks again, through ``CloudLink.gate``: a cloud request goes out only when it matches,
field for field, an approved operation that the gateway has consumed and not yet finished, and
each operation can be sent once. Nothing here retries or picks another provider (ADR-0009).

Each send is counted against the model's limits first (``CloudUsageLedger.reserve``, ADR-0023). A
send over a limit is refused before the router is called, and is never sent anywhere else.

Content refused before a card is made:
- RESTRICTED: anything that looks like a secret (API keys, private keys, passwords) never goes to
  any cloud.
- PRIVATE to a model whose free tier may be used for training (Gemini) is refused. The owner marks
  content PUBLIC by ticking "This contains nothing private"; everything else is PRIVATE.
Refusals never repeat the owner's text.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Generator
from typing import TYPE_CHECKING, Any, Literal

from syrion_runtime.gateway import (
    OperationFields,
    OperationRequest,
    PermissionGateway,
    RiskTier,
    ToolSpec,
)
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.registry import ModelRegistry, ModelSpec, estimate_tokens
from syrion_runtime.llm.router import LLMRouter
from syrion_runtime.llm.types import MAX_MESSAGE_CHARS, MAX_MESSAGES, ChatMessage, ChatRequest

if TYPE_CHECKING:
    from syrion_runtime.tools.cloud_usage import CloudUsageLedger

TOOL = "cloud.chat"
Classification = Literal["PUBLIC", "PRIVATE"]
HistoryMode = Literal["full", "new"]
CloudCode = Literal[
    "restricted",
    "private_to_trainer",
    "context_too_long",
    "invalid_params",
    "unavailable",
    "daily_limit",  # Syrion's limit for the model in the last 24 hours is reached (ADR-0023)
    "spend_cap",  # the request could take this month's charges past the model's cap
    "source_off",  # the provider is switched off in Settings -> Sources (ADR-0029)
]

_PARAM_KEYS = frozenset(
    {"provider", "model", "messages", "max_tokens", "classification", "history", "estimate"}
)
_ESTIMATE_KEYS = frozenset({"prompt_tokens", "max_reply_tokens", "paid_cost_micro_usd"})

# Shapes of secrets that must never leave the PC. A match blocks the whole request; the owner is
# told which kind was found, never where or what it was.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a Groq API key", re.compile(r"\bgsk_[A-Za-z0-9]{20,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}")),
    ("an API key (sk-)", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("a GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}")),
    ("a GitHub token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}")),
    ("an AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("a private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("a password", re.compile(r"(?i)\b(?:password|passwd|pwd)\s*[:=]\s*\S+")),
)


class CloudRefused(ValueError):  # noqa: N818 - a refusal, like the file tools' FileRefused
    """A cloud request that may not be made. ``code`` is stable; the detail never quotes content."""

    def __init__(self, code: CloudCode, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code: CloudCode = code
        self.detail = detail


def find_secret(texts: list[str]) -> str | None:
    """The kind of the first secret found in any text, or None."""
    for text in texts:
        for kind, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                return kind
    return None


def paid_cost_micro_usd(spec: ModelSpec, prompt_tokens: int, reply_tokens: int) -> int:
    """What the request would cost at most on the paid tier, rounded up to a micro-dollar."""
    total = prompt_tokens * spec.price_in + reply_tokens * spec.price_out
    return -(-total // 1_000_000)


def estimate(spec: ModelSpec, request: ChatRequest) -> dict[str, int]:
    prompt = estimate_tokens(request)
    return {
        "prompt_tokens": prompt,
        "max_reply_tokens": request.max_tokens,
        "paid_cost_micro_usd": paid_cost_micro_usd(spec, prompt, request.max_tokens),
    }


def check_content(spec: ModelSpec, texts: list[str], classification: str) -> None:
    """The content rules, shared by the chat (before a card is made) and the validator."""
    kind = find_secret(texts)
    if kind is not None:
        raise CloudRefused(
            "restricted",
            f"the message or the earlier messages contain what looks like {kind}; secrets are "
            "never sent to a cloud provider",
        )
    if spec.free_tier_trains and classification != "PUBLIC":
        raise CloudRefused(
            "private_to_trainer",
            f"{spec.provider} may use free-tier requests to improve its products, so it only gets "
            'content you mark "This contains nothing private"',
        )


def request_of(params: dict[str, Any]) -> ChatRequest:
    """The exact router request an operation's parameters describe."""
    return ChatRequest(
        messages=tuple(
            ChatMessage(role=m["role"], content=m["content"]) for m in params["messages"]
        ),
        model=params["model"],
        max_tokens=params["max_tokens"],
    )


class CloudLink:
    """Joins the cloud.chat tool, the LLM router and the gateway, which are built apart.

    ``app.py`` puts ``cloud_tools(link)`` in the gateway's registry, gives ``link.gate`` to the
    router as its cloud gate, then attaches both and the usage ledger. Until attached, every cloud
    request is refused.
    """

    def __init__(self, enabled: Callable[[str], bool] | None = None) -> None:
        # Whether a provider's source switch is on (ADR-0029); checked at proposal and again
        # before sending.
        self._enabled = enabled
        self._registry: ModelRegistry | None = None
        self._router: LLMRouter | None = None
        self._gateway: PermissionGateway | None = None
        self._usage: CloudUsageLedger | None = None
        self._lock = threading.Lock()
        self._sent: set[str] = set()

    def attach(
        self, *, router: LLMRouter, gateway: PermissionGateway, usage: CloudUsageLedger
    ) -> None:
        self._registry, self._router, self._gateway = router.registry, router, gateway
        self._usage = usage

    @property
    def registry(self) -> ModelRegistry:
        if self._registry is None:
            raise CloudRefused("unavailable", "the cloud link is not set up")
        return self._registry

    # -- the operation ----------------------------------------------------------------------------

    def validate(self, operation: OperationFields) -> None:
        """Check a proposed or frozen cloud.chat operation. Raises CloudRefused."""
        params = operation.params
        if set(params) != _PARAM_KEYS:
            raise CloudRefused("invalid_params", f"parameters must be {sorted(_PARAM_KEYS)}")
        model, provider = params["model"], params["provider"]
        if not isinstance(model, str) or not isinstance(provider, str):
            raise CloudRefused("invalid_params", "provider and model must be text")
        try:
            spec = self.registry.get(model)
        except LLMError:
            raise CloudRefused("invalid_params", "the model is not registered") from None
        if not spec.cloud or spec.provider != provider:
            raise CloudRefused("invalid_params", "the model is not a cloud model of that provider")
        if self._enabled is not None and not self._enabled(provider):
            raise CloudRefused("source_off", f"{provider} is switched off in Settings")
        if operation.target != f"{provider}/{model}":
            raise CloudRefused("invalid_params", "the target must be provider/model")
        messages = params["messages"]
        if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
            raise CloudRefused("invalid_params", f"send 1 to {MAX_MESSAGES} messages")
        for message in messages:
            if (
                not isinstance(message, dict)
                or set(message) != {"role", "content"}
                or message["role"] not in ("user", "assistant")
                or not isinstance(message["content"], str)
                or not 1 <= len(message["content"]) <= MAX_MESSAGE_CHARS
            ):
                raise CloudRefused(
                    "invalid_params", "each message is a user or assistant role and its text"
                )
        if messages[-1]["role"] != "user":
            raise CloudRefused("invalid_params", "the last message must be the owner's")
        max_tokens = params["max_tokens"]
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool):
            raise CloudRefused("invalid_params", "max_tokens must be a whole number")
        if params["classification"] not in ("PUBLIC", "PRIVATE"):
            raise CloudRefused("invalid_params", "classification must be PUBLIC or PRIVATE")
        if params["history"] not in ("full", "new"):
            raise CloudRefused("invalid_params", "history must be full or new")
        if params["history"] == "new" and len(messages) != 1:
            raise CloudRefused("invalid_params", "history new sends only the new message")
        check_content(spec, [m["content"] for m in messages], params["classification"])
        try:
            request = request_of(params)
            self.registry.check(request)
        except LLMError as error:
            raise CloudRefused("context_too_long", error.detail) from None
        except ValueError:
            raise CloudRefused("invalid_params", "the messages are not a valid request") from None
        given = params["estimate"]
        if not isinstance(given, dict) or set(given) != _ESTIMATE_KEYS:
            raise CloudRefused("invalid_params", f"estimate must be {sorted(_ESTIMATE_KEYS)}")
        if given != estimate(spec, request):
            raise CloudRefused("invalid_params", "the estimate does not match the request")

    def stream(self, operation: OperationRequest) -> Generator[Any, None, dict[str, Any]]:
        """Count the consumed operation against its limits, then send it once through the router;
        yields its chunks."""
        if self._router is None or self._usage is None:
            raise CloudRefused("unavailable", "the cloud link is not set up")
        request = request_of(operation.params)
        spec = self.registry.get(operation.params["model"])
        key = operation.operation_hash()
        self._usage.reserve(spec, key, operation.params["estimate"])  # raises over a limit
        usage = None
        done_reason = None
        chars = 0
        outcome, code = "cancelled", None
        try:
            for chunk in self._router.stream(request, approval=key):
                chars += len(chunk.content)
                if chunk.done:
                    usage, done_reason = chunk.usage, chunk.done_reason
                yield chunk
            outcome = "ok"
        except GeneratorExit:
            raise
        except Exception as error:
            outcome, code = "error", str(getattr(error, "code", "") or "tool_error")
            raise
        finally:
            self._usage.finish(
                spec,
                key,
                outcome=outcome,
                error_code=code,
                prompt_tokens=usage.prompt_tokens if usage else None,
                completion_tokens=usage.completion_tokens if usage else None,
                reply_chars=chars,
            )
        return {
            "provider": operation.params["provider"],
            "model": operation.params["model"],
            "prompt_tokens": usage.prompt_tokens if usage else 0,
            "completion_tokens": usage.completion_tokens if usage else 0,
            "done_reason": done_reason,
            "reply_chars": chars,
        }

    # -- the router's check -----------------------------------------------------------------------

    def gate(self, spec: ModelSpec, request: ChatRequest, approval: str | None) -> None:
        """The router's cloud gate: the request must be a consumed, unsent, identical operation."""
        if self._gateway is None or approval is None:
            raise LLMError(
                "approval_required",
                f"sending to {spec.provider} needs your approval for this message",
            )
        operation = self._gateway.consumed_operation(approval)
        if operation is None or operation.tool != TOOL:
            raise LLMError("approval_required", "no approved cloud request matches this one")
        try:
            approved = request_of(operation.params)
        except (KeyError, TypeError, ValueError):
            raise LLMError("approval_required", "the approved request is unreadable") from None
        if approved != request or spec.name != operation.params["model"]:
            raise LLMError("approval_required", "the request differs from what was approved")
        with self._lock:
            if approval in self._sent:
                raise LLMError("approval_required", "this approval was already used")
            self._sent.add(approval)


def cloud_tools(link: CloudLink) -> list[ToolSpec]:
    return [
        ToolSpec(
            TOOL,
            RiskTier.R2,
            reversible=False,  # what was sent can't be taken back
            validate=link.validate,
            stream=link.stream,
        )
    ]
