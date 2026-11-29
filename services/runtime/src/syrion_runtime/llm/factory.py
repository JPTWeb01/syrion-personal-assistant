"""Build the router the runtime and the CLI use: Ollama only until Phase 4 adds cloud providers."""

from __future__ import annotations

from sqlalchemy import Engine

from syrion_runtime.gateway.stop import active_stop_id
from syrion_runtime.llm.ollama import OllamaProvider
from syrion_runtime.llm.registry import ModelRegistry
from syrion_runtime.llm.router import LLMRouter
from syrion_runtime.llm.usage import UsageLog
from syrion_runtime.settings import Settings


def create_router(settings: Settings, engine: Engine) -> tuple[LLMRouter, OllamaProvider]:
    """The router and its Ollama provider; close the provider when done."""
    ollama = OllamaProvider(settings.ollama_url, keep_alive=settings.ollama_keep_alive)

    def stopped() -> bool:
        with engine.connect() as connection:
            return active_stop_id(connection) is not None

    router = LLMRouter(
        ModelRegistry(),
        {ollama.name: ollama},
        usage=UsageLog(engine),
        stopped=stopped,
    )
    return router, ollama
