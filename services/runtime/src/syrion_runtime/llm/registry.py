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
    ModelSpec("gemma3:4b", "ollama", "Long documents, no tools", 16384, False, True, "no", 2.70),
)
DEFAULT_MODEL = INSTRUCT_4B


def estimate_tokens(request: ChatRequest) -> int:
    chars = sum(len(m.content) + len(m.tool_name or "") for m in request.messages)
    chars += sum(len(json.dumps(c.arguments)) for m in request.messages for c in m.tool_calls)
    chars += sum(len(json.dumps(t.model_dump())) for t in request.tools)
    if request.response_schema is not None:
        chars += len(json.dumps(request.response_schema))
    return chars // CHARS_PER_TOKEN + TOKENS_PER_MESSAGE * len(request.messages)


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
