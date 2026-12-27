"""The models Syrion may use and what each can do, from the 2026-11-28 benchmark
(docs/benchmarks/2026-11-28-ollama.md). A model that is not listed here cannot be used.

The checks run before anything is sent: an unknown model, a missing capability or a request that
cannot fit the context window is refused with an explanation, never quietly sent elsewhere.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.types import ChatRequest

# A conservative estimate: about 3 characters per token for English and code, plus a little per
# message for the chat template. It errs towards refusing a request that might not fit.
CHARS_PER_TOKEN = 3
TOKENS_PER_MESSAGE = 8
TOKENS_PER_IMAGE = 300  # Gemma 3 turns a picture into 256 tokens

# "no": the model cannot reason first. "optional": it reasons only when asked (think on/off).
# "always": it reasons before every reply and cannot be told not to (the Thinking-2507 builds);
# the router then asks for the reasoning separately so it never leaks into the reply (ADR-0018).
Thinking = Literal["no", "optional", "always"]


@dataclass(frozen=True, slots=True)
class ModelSpec:
    name: str  # the provider's name for it, e.g. "qwen3:4b"
    provider: str
    role: str
    num_ctx: int  # the context window Syrion asks for (from the benchmark, not the maximum)
    tools: bool
    structured: bool
    thinking: Thinking
    memory_gib: float  # measured at num_ctx; the resource guard (Phase 3b) uses it
    # Cloud models only (ADR-0021). Prices are the paid tier's, in micro-dollars per million
    # tokens (integers: the gateway refuses decimals). Syrion uses the free tier only, so they are
    # what a request would cost if billing were ever on, for the estimate on the approval card.
    price_in: int = 0
    price_out: int = 0
    # Whether the provider may use free-tier requests to improve its products (and have people
    # read them). PRIVATE content is never sent to such a model.
    free_tier_trains: bool = False
    checked: str = ""  # when and where the facts above were read
    # The provider's free-tier daily limits for this model (ADR-0023); None: it sets none. Syrion's
    # own defaults sit a tenth below them (``default_daily_requests``), and the owner can change
    # them with ``syrion cloud limits``.
    free_requests_per_day: int = 0
    free_tokens_per_day: int | None = None
    limits_checked: str = ""
    # Reads pictures as well as text (ADR-0065). Only a local model is ever sent one.
    vision: bool = False

    @property
    def default_daily_requests(self) -> int:
        return self.free_requests_per_day * 9 // 10

    @property
    def default_daily_tokens(self) -> int | None:
        return None if self.free_tokens_per_day is None else self.free_tokens_per_day * 9 // 10

    @property
    def cloud(self) -> bool:
        return self.provider in CLOUD_PROVIDERS


CLOUD_PROVIDERS = frozenset({"groq", "gemini"})

# The qwen3:4b tag in Ollama is the Thinking-2507 build, which always reasons first, so the default
# is the instruct build of the same model (ADR-0018); its memory figure is measured separately.
INSTRUCT_4B = "qwen3:4b-instruct-2507-q4_K_M"

DEFAULT_MODELS: tuple[ModelSpec, ...] = (
    ModelSpec(INSTRUCT_4B, "ollama", "Default: chat, agents, tools", 8192, True, True, "no", 3.61),
    ModelSpec(
        "qwen3:4b", "ollama", "Reasoning (always thinks first)", 8192, True, True, "always", 3.61
    ),
    ModelSpec(
        "qwen3:8b", "ollama", "Higher quality, short context", 4096, True, True, "optional", 5.20
    ),
    ModelSpec(
        "gemma3:4b",
        "ollama",
        "Long documents and pictures, no tools",
        16384,
        False,
        True,
        "no",
        2.70,
        vision=True,
    ),
    # Cloud models, free tier only (ADR-0021). Every request to one needs its own approval.
    # Groq's free plan allows 8,000 tokens a minute, so one request can't be larger than that.
    # Its Models page doesn't say which models call tools or give structured output, so both stay
    # off until a request confirms them.
    ModelSpec(
        "openai/gpt-oss-120b",
        "groq",
        "Cloud (Groq): strong and fast",
        8000,
        False,
        False,
        "always",
        0.0,
        price_in=150_000,
        price_out=600_000,
        checked="2026-11-29, console.groq.com/docs/models",
        free_requests_per_day=1000,
        free_tokens_per_day=200_000,
        limits_checked="2026-11-30, console.groq.com/docs/rate-limits",
    ),
    ModelSpec(
        "openai/gpt-oss-20b",
        "groq",
        "Cloud (Groq): lighter and quicker",
        8000,
        False,
        False,
        "always",
        0.0,
        price_in=75_000,
        price_out=300_000,
        checked="2026-11-29, console.groq.com/docs/models",
        free_requests_per_day=1000,
        free_tokens_per_day=200_000,
        limits_checked="2026-11-30, console.groq.com/docs/rate-limits",
    ),
    # Gemini takes about a million tokens; Syrion asks for 32,768 so every payload stays short
    # enough to read on its approval card. Google may use free-tier requests (free_tier_trains).
    ModelSpec(
        "gemini-3.5-flash-lite",
        "gemini",
        "Cloud (Gemini): everyday, long documents",
        32768,
        True,
        True,
        "no",
        0.0,
        price_in=300_000,
        price_out=2_500_000,
        free_tier_trains=True,
        checked="2026-11-29, aistudio.google.com/docs/pricing",
        free_requests_per_day=500,
        limits_checked="2026-11-30, aistudio.google.com/rate-limit (the owner's free tier)",
    ),
    # Its paid price rises to 1.50 / 7.50 dollars on 2027-01-01 (the pricing page).
    ModelSpec(
        "gemini-3.8-flash",
        "gemini",
        "Cloud (Gemini): harder questions",
        32768,
        True,
        True,
        "no",
        0.0,
        price_in=750_000,
        price_out=3_750_000,
        free_tier_trains=True,
        checked="2026-11-29, aistudio.google.com/docs/pricing",
        free_requests_per_day=20,
        limits_checked="2026-11-30, aistudio.google.com/rate-limit (the owner's free tier)",
    ),
)
DEFAULT_MODEL = INSTRUCT_4B


def estimate_tokens(request: ChatRequest) -> int:
    chars = sum(len(m.content) + len(m.tool_name or "") for m in request.messages)
    chars += sum(len(json.dumps(c.arguments)) for m in request.messages for c in m.tool_calls)
    chars += sum(len(json.dumps(t.model_dump())) for t in request.tools)
    if request.response_schema is not None:
        chars += len(json.dumps(request.response_schema))
    images = sum(len(m.images) for m in request.messages)
    return (
        chars // CHARS_PER_TOKEN
        + TOKENS_PER_MESSAGE * len(request.messages)
        + TOKENS_PER_IMAGE * images
    )


class ModelRegistry:
    def __init__(self, models: Iterable[ModelSpec] = DEFAULT_MODELS, default: str = DEFAULT_MODEL):
        self._models = {m.name: m for m in models}
        if default not in self._models:
            raise ValueError(f"the default model {default!r} is not registered")
        self.default = default

    def all(self) -> list[ModelSpec]:
        return list(self._models.values())

    def get(self, name: str | None) -> ModelSpec:
        spec = self._models.get(name or self.default)
        if spec is None:
            known = ", ".join(self._models)
            raise LLMError("unknown_model", f"{name} is not a registered model (known: {known})")
        return spec

    def check(self, request: ChatRequest) -> ModelSpec:
        """The model for this request, after checking that it can do what is asked."""
        spec = self.get(request.model)
        if request.tools and not spec.tools:
            raise LLMError("capability_missing", f"{spec.name} cannot call tools")
        if request.response_schema is not None and not spec.structured:
            raise LLMError("capability_missing", f"{spec.name} has no structured output")
        if any(m.images for m in request.messages):
            if spec.cloud:
                raise LLMError("capability_missing", "pictures are only ever read by a local model")
            if not spec.vision:
                raise LLMError("capability_missing", f"{spec.name} can't read pictures")
        if request.think and spec.thinking == "no":
            raise LLMError("capability_missing", f"{spec.name} has no thinking mode")
        needed = estimate_tokens(request) + request.max_tokens
        if needed > spec.num_ctx:
            raise LLMError(
                "context_too_long",
                f"about {needed} tokens (prompt and reply) but {spec.name} is set to "
                f"{spec.num_ctx}; shorten the conversation or choose a longer-context model",
            )
        return spec
