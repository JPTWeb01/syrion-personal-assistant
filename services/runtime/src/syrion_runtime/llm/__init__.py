"""Model access: the LLM router, the model registry and provider adapters (ADR-0018)."""

from syrion_runtime.llm.breaker import CircuitBreaker
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.guard import Fit, ResourceGuard
from syrion_runtime.llm.ollama import (
    LoadedModel,
    OllamaProvider,
    ProviderHealth,
    check_loopback_url,
)
from syrion_runtime.llm.registry import DEFAULT_MODELS, ModelRegistry, ModelSpec
from syrion_runtime.llm.router import LLMRouter, ModelStatus, Provider
from syrion_runtime.llm.types import (
    ChatMessage,
    ChatRequest,
    ChatResult,
    Chunk,
    ToolCall,
    ToolDefinition,
    Usage,
)
from syrion_runtime.llm.usage import UsageLog

__all__ = [
    "DEFAULT_MODELS",
    "ChatMessage",
    "ChatRequest",
    "ChatResult",
    "Chunk",
    "CircuitBreaker",
    "Fit",
    "LLMError",
    "LLMRouter",
    "LoadedModel",
    "ModelRegistry",
    "ModelSpec",
    "ModelStatus",
    "OllamaProvider",
    "Provider",
    "ProviderHealth",
    "ResourceGuard",
    "ToolCall",
    "ToolDefinition",
    "Usage",
    "UsageLog",
    "check_loopback_url",
]
