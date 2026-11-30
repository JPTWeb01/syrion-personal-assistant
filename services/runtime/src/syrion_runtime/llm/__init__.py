"""Model access: the LLM router, the model registry and provider adapters (ADR-0018)."""

from syrion_runtime.llm.breaker import CircuitBreaker
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.gemini_provider import GeminiProvider
from syrion_runtime.llm.groq_provider import GroqProvider
from syrion_runtime.llm.guard import Fit, ResourceGuard
from syrion_runtime.llm.ollama import (
    LoadedModel,
    OllamaProvider,
    ProviderHealth,
    check_loopback_url,
)
from syrion_runtime.llm.registry import CLOUD_PROVIDERS, DEFAULT_MODELS, ModelRegistry, ModelSpec
from syrion_runtime.llm.router import CloudGate, LLMRouter, ModelStatus, Provider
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
    "CLOUD_PROVIDERS",
    "DEFAULT_MODELS",
    "ChatMessage",
    "ChatRequest",
    "ChatResult",
    "Chunk",
    "CircuitBreaker",
    "CloudGate",
    "Fit",
    "GeminiProvider",
    "GroqProvider",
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
